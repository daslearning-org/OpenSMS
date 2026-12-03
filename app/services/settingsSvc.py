""" Persisted Settings for OpenSMS.

This module is deliberately free of Kivy, jnius and Android imports so the
Settings contract can be tested on any platform. It takes an explicit path and
holds only a process-local write lock, never Settings themselves.
"""

import json
import math
import os
import re
import tempfile
import threading

from services.config import app_name
from services.webhookSvc import (
    ALLOWED_SENDERS_MAX,
    BACKOFF_MAX_COUNT,
    BACKOFF_MAX_SECONDS,
    BACKOFF_MIN_COUNT,
    CAPACITY_MAX,
    CAPACITY_MIN,
    DEFAULT_STRIP_MODE,
    KEYWORD_MAX_LENGTH,
    LEGACY_WEBHOOK_ID,
    MAX_ATTEMPTS_MAX,
    MAX_ATTEMPTS_MIN,
    MAX_WEBHOOKS,
    NAME_MAX_LENGTH,
    SENDER_MAX_LENGTH,
    STRIP_MODES,
    TIMEOUT_MAX,
    TIMEOUT_MIN,
    default_webhook_delivery,
    has_target_credentials,
    is_valid_keyword,
    is_valid_target,
    normalize_allowed_senders,
    normalize_webhook_delivery,
    normalize_webhook_entry,
    new_webhook_id,
)

# Port range from the API contract in docs/remote-api.md. The Webhook retry
# ranges live with the delivery defaults in webhookSvc.
DEFAULT_PORT = 9292
DEFAULT_BOOT = False
PORT_MIN = 1025
PORT_MAX = 65535
SECRET_MAX_LENGTH = 256

TOP_LEVEL_FIELDS = {
    "port",
    "boot",
    "webhook_delivery",
    "webhooks",
    "revision",
}
LEGACY_TOP_LEVEL_FIELDS = TOP_LEVEL_FIELDS | {"webhook"}
REQUIRED_TOP_LEVEL_FIELDS = ("port", "boot", "webhook_delivery", "webhooks")
DELIVERY_FIELDS = {"timeout", "max_attempts", "backoff", "capacity"}
WEBHOOK_ENTRY_FIELDS = {
    "id",
    "name",
    "enabled",
    "url",
    "secret",
    "keyword",
    "strip_prefix",
    "allowed_senders",
}
REQUIRED_WEBHOOK_ENTRY_FIELDS = (
    "enabled",
    "url",
    "keyword",
    "strip_prefix",
    "allowed_senders",
)
LEGACY_WEBHOOK_FIELDS = {
    "enabled",
    "url",
    "secret",
    "timeout",
    "max_attempts",
    "backoff",
    "capacity",
}
WEBHOOK_ID_PATTERN = re.compile(r"^wh_[a-z0-9]{6,16}$")


class SettingsValidationError(ValueError):
    """A malformed or out-of-range write (HTTP 422)."""


class SettingsRuleError(SettingsValidationError):
    """A schema-valid write that breaks a business rule (HTTP 400)."""


class SettingsRevisionConflict(Exception):
    """The write expected a Revision the stored Settings no longer have."""

    def __init__(self, expected: int, current: int):
        self.expected = expected
        self.current = current
        self.detail = (
            f"Revision conflict: expected {expected}, current revision is {current}"
        )
        super().__init__(self.detail)


class SettingsLoadError(ValueError):
    """Existing Settings could not be read as a JSON object."""

## Defaults

def default_webhook_settings() -> dict:
    """Return the dispatcher-owned delivery defaults."""
    return default_webhook_delivery()

def default_settings() -> dict:
    return {
        "app": app_name,
        "port": DEFAULT_PORT,
        "boot": DEFAULT_BOOT,
        "permissions": False,
        "revision": 0,
        "webhook_delivery": default_webhook_settings(),
        "webhooks": [],
    }

## Load

def _reject_non_finite_json_number(value: str) -> None:
    raise ValueError(f"Non-finite JSON number: {value}")


def _finite_json_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"Non-finite JSON number: {value}")
    return number


def _legacy_webhook_entry(legacy: dict) -> dict:
    """Migrate the single legacy Webhook object into one array entry."""
    extras = {
        key: value for key, value in legacy.items()
        if key not in LEGACY_WEBHOOK_FIELDS
    }
    entry = normalize_webhook_entry(
        {
            **extras,
            "id": LEGACY_WEBHOOK_ID,
            "enabled": legacy.get("enabled", False),
            "url": legacy.get("url", ""),
            "secret": legacy.get("secret", ""),
            "keyword": "",
            "strip_prefix": DEFAULT_STRIP_MODE,
            "allowed_senders": [],
        },
        keep_unknown=True,
    )
    entry["id"] = LEGACY_WEBHOOK_ID
    return entry

def _normalize_stored_webhooks(raw_webhooks) -> list:
    if not isinstance(raw_webhooks, list):
        return []
    entries = []
    seen_ids = set()
    for index, raw_entry in enumerate(raw_webhooks):
        if not isinstance(raw_entry, dict):
            continue
        entry = normalize_webhook_entry(
            raw_entry, index, keep_unknown=True
        )
        if entry["id"] in seen_ids:
            entry["id"] = f"wh_{index:08x}"
            while entry["id"] in seen_ids:
                entry["id"] = new_webhook_id()
        seen_ids.add(entry["id"])
        entries.append(entry)
    return entries

def load_settings(config_path: str, *, strict: bool = False) -> dict:
    """Load Settings, filling missing fields from the defaults.

    Unknown fields, at the top level and inside each Webhook entry, are kept
    so a later write can preserve them. A missing file always means defaults.
    A legacy single `webhook` object is migrated to a one-element `webhooks`
    array; the next write persists the new shape. With ``strict=True``, an
    existing file that cannot be read as a JSON object raises
    ``SettingsLoadError`` so callers can report unknown instead of defaults.
    """
    settings = default_settings()
    try:
        with open(config_path, "r", encoding="utf-8") as config_file:
            if strict:
                raw = json.load(
                    config_file,
                    parse_float=_finite_json_float,
                    parse_constant=_reject_non_finite_json_number,
                )
            else:
                raw = json.load(config_file)
    except FileNotFoundError:
        return settings
    except Exception as exc:
        if strict:
            raise SettingsLoadError("Existing Settings could not be read") from exc
        return settings
    if not isinstance(raw, dict):
        if strict:
            raise SettingsLoadError("Existing Settings must be a JSON object")
        return settings

    for key, value in raw.items():
        if key in ("webhook", "webhooks", "webhook_delivery"):
            continue
        settings[key] = value

    legacy = raw.get("webhook")
    if "webhooks" in raw:
        if isinstance(legacy, dict):
            print(
                "Both webhooks and a legacy webhook exist in config; "
                "using webhooks and ignoring the legacy object."
            )
        settings["webhooks"] = _normalize_stored_webhooks(raw.get("webhooks"))
        delivery_raw = raw.get("webhook_delivery")
        if isinstance(delivery_raw, dict):
            settings["webhook_delivery"] = normalize_webhook_delivery(
                delivery_raw, keep_unknown=True
            )
        elif isinstance(legacy, dict):
            settings["webhook_delivery"] = normalize_webhook_delivery(legacy)
        else:
            settings["webhook_delivery"] = normalize_webhook_delivery(None)
    elif isinstance(legacy, dict):
        settings["webhooks"] = [_legacy_webhook_entry(legacy)]
        settings["webhook_delivery"] = normalize_webhook_delivery(legacy)
    else:
        settings["webhooks"] = []
        delivery_raw = raw.get("webhook_delivery")
        settings["webhook_delivery"] = normalize_webhook_delivery(
            delivery_raw,
            keep_unknown=isinstance(delivery_raw, dict),
        )
    return settings

def get_revision(settings: dict) -> int:
    try:
        return int(settings.get("revision") or 0)
    except (TypeError, ValueError):
        return 0

## Validation

def _is_int(value) -> bool:
    """JSON integers only: `true` is not a port, and `1.0` is not an integer."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_valid_port(value) -> bool:
    """Whether `value` is a JSON integer inside the API port range."""
    return _is_int(value) and PORT_MIN <= value <= PORT_MAX


def _unknown_field_error(prefix: str, unknown) -> SettingsValidationError:
    names = ", ".join(sorted(unknown))
    return SettingsValidationError(f"Unknown field(s) in {prefix}: {names}")


def _validate_int_range(value, name: str, low: int, high: int) -> int:
    if not _is_int(value) or not low <= value <= high:
        raise SettingsValidationError(
            f"{name} must be an integer between {low} and {high}"
        )
    return value


def _validate_backoff(value, prefix: str = "webhook_delivery.backoff") -> list:
    if not isinstance(value, list) or not (
        BACKOFF_MIN_COUNT <= len(value) <= BACKOFF_MAX_COUNT
    ):
        raise SettingsValidationError(
            f"{prefix} must be a list of "
            f"{BACKOFF_MIN_COUNT}-{BACKOFF_MAX_COUNT} integers"
        )
    normalized = []
    for index, wait_for in enumerate(value):
        if (
            not _is_int(wait_for)
            or wait_for < 1
            or wait_for > BACKOFF_MAX_SECONDS
        ):
            raise SettingsValidationError(
                f"{prefix}[{index}] must be an integer between 1 and "
                f"{BACKOFF_MAX_SECONDS}"
            )
        normalized.append(wait_for)
    return normalized


def _validate_delivery(value) -> dict:
    if not isinstance(value, dict):
        raise SettingsValidationError("webhook_delivery must be an object")
    unknown = set(value) - DELIVERY_FIELDS
    if unknown:
        raise _unknown_field_error("webhook_delivery", unknown)
    missing = DELIVERY_FIELDS - set(value)
    if missing:
        raise SettingsValidationError(
            "Missing required webhook_delivery field: "
            + ", ".join(sorted(missing))
        )
    return {
        "timeout": _validate_int_range(
            value["timeout"],
            "webhook_delivery.timeout",
            TIMEOUT_MIN,
            TIMEOUT_MAX,
        ),
        "max_attempts": _validate_int_range(
            value["max_attempts"],
            "webhook_delivery.max_attempts",
            MAX_ATTEMPTS_MIN,
            MAX_ATTEMPTS_MAX,
        ),
        "backoff": _validate_backoff(value["backoff"]),
        "capacity": _validate_int_range(
            value["capacity"],
            "webhook_delivery.capacity",
            CAPACITY_MIN,
            CAPACITY_MAX,
        ),
    }


def _validate_webhook_entry(
    value, index: int, *, check_secret_length: bool = True
) -> dict:
    prefix = f"webhooks[{index}]"
    if not isinstance(value, dict):
        raise SettingsValidationError(f"{prefix} must be an object")
    unknown = set(value) - WEBHOOK_ENTRY_FIELDS
    if unknown:
        raise _unknown_field_error(prefix, unknown)
    missing = [
        field for field in REQUIRED_WEBHOOK_ENTRY_FIELDS
        if field not in value
    ]
    if missing:
        raise SettingsValidationError(
            f"Missing required {prefix} field: " + ", ".join(missing)
        )

    enabled = value["enabled"]
    if not isinstance(enabled, bool):
        raise SettingsValidationError(f"{prefix}.enabled must be a boolean")

    url = value["url"]
    if not isinstance(url, str):
        raise SettingsValidationError(f"{prefix}.url must be a string")

    keyword = value["keyword"]
    if not isinstance(keyword, str):
        raise SettingsValidationError(f"{prefix}.keyword must be a string")
    keyword = keyword.strip()
    if not is_valid_keyword(keyword):
        raise SettingsValidationError(
            f"{prefix}.keyword must be 1-{KEYWORD_MAX_LENGTH} characters: "
            "letters, digits, #, _ or - (empty means catch-all)"
        )

    strip_prefix = value["strip_prefix"]
    if strip_prefix not in STRIP_MODES:
        raise SettingsValidationError(
            f"{prefix}.strip_prefix must be one of: "
            + ", ".join(STRIP_MODES)
        )

    allowed_senders = value["allowed_senders"]
    if not isinstance(allowed_senders, list):
        raise SettingsValidationError(
            f"{prefix}.allowed_senders must be a list of strings"
        )
    if len(allowed_senders) > ALLOWED_SENDERS_MAX:
        raise SettingsValidationError(
            f"{prefix}.allowed_senders must hold at most "
            f"{ALLOWED_SENDERS_MAX} entries"
        )
    normalized_senders = []
    for sender_index, sender in enumerate(allowed_senders):
        if not isinstance(sender, str):
            raise SettingsValidationError(
                f"{prefix}.allowed_senders[{sender_index}] must be a string"
            )
        sender = sender.strip()
        if not sender or len(sender) > SENDER_MAX_LENGTH:
            raise SettingsValidationError(
                f"{prefix}.allowed_senders[{sender_index}] must be 1-"
                f"{SENDER_MAX_LENGTH} characters"
            )
        normalized_senders.append(sender)
    normalized_senders = normalize_allowed_senders(normalized_senders)

    normalized = {
        "enabled": enabled,
        "url": url.strip(),
        "keyword": keyword,
        "strip_prefix": strip_prefix,
        "allowed_senders": normalized_senders,
    }
    if "id" in value:
        webhook_id = value["id"]
        if not isinstance(webhook_id, str) or not WEBHOOK_ID_PATTERN.match(
            webhook_id
        ):
            raise SettingsValidationError(
                f"{prefix}.id must look like wh_ followed by 6-16 lowercase "
                "letters or digits"
            )
        normalized["id"] = webhook_id
    if "name" in value:
        name = value["name"]
        if not isinstance(name, str):
            raise SettingsValidationError(f"{prefix}.name must be a string")
        if len(name.strip()) > NAME_MAX_LENGTH:
            raise SettingsValidationError(
                f"{prefix}.name must be at most {NAME_MAX_LENGTH} characters"
            )
        normalized["name"] = name.strip()
    if "secret" in value:
        secret = value["secret"]
        if not isinstance(secret, str):
            raise SettingsValidationError(
                f"{prefix}.secret must be a string"
            )
        if check_secret_length and len(secret) > SECRET_MAX_LENGTH:
            raise SettingsValidationError(
                f"{prefix}.secret must be at most "
                f"{SECRET_MAX_LENGTH} characters"
            )
        normalized["secret"] = secret
    return normalized


def _validate_webhooks(value, *, check_secret_length: bool = True) -> list:
    if not isinstance(value, list):
        raise SettingsValidationError("webhooks must be a list")
    if len(value) > MAX_WEBHOOKS:
        raise SettingsValidationError(
            f"webhooks must hold at most {MAX_WEBHOOKS} entries"
        )
    normalized = []
    seen_ids = set()
    for index, entry in enumerate(value):
        normalized_entry = _validate_webhook_entry(
            entry, index, check_secret_length=check_secret_length
        )
        webhook_id = normalized_entry.get("id")
        if webhook_id is not None:
            if webhook_id in seen_ids:
                raise SettingsValidationError(
                    f"Duplicate webhook id: {webhook_id}"
                )
            seen_ids.add(webhook_id)
        normalized.append(normalized_entry)
    return normalized


def _validate_legacy_webhook(value) -> dict:
    if not isinstance(value, dict):
        raise SettingsValidationError("webhook must be an object")
    unknown = set(value) - LEGACY_WEBHOOK_FIELDS
    if unknown:
        raise _unknown_field_error("webhook", unknown)
    required = ("enabled", "url", "timeout", "max_attempts", "backoff", "capacity")
    for field in required:
        if field not in value:
            raise SettingsValidationError(
                f"Missing required webhook field: {field}"
            )
    entry = _validate_webhook_entry(
        {
            "enabled": value["enabled"],
            "url": value["url"],
            "keyword": "",
            "strip_prefix": _default_strip_mode(),
            "allowed_senders": [],
            **(
                {"secret": value["secret"]}
                if "secret" in value
                else {}
            ),
        },
        0,
    )
    delivery = _validate_delivery({
        "timeout": value["timeout"],
        "max_attempts": value["max_attempts"],
        "backoff": value["backoff"],
        "capacity": value["capacity"],
    })
    return {"webhook": entry, "webhook_delivery": delivery}


def _default_strip_mode() -> str:
    return DEFAULT_STRIP_MODE


def validate_settings_payload(
    payload, *, check_secret_length: bool = True
) -> dict:
    """Validate a PUT body and return the normalized writable subset.

    Only schema and range checks happen here, so a malformed field is reported
    before a stale Revision. Business rules live in `validate_business_rules`.
    The legacy single `webhook` object is accepted as a one-release shim and
    marked with an internal `_legacy_shim` flag for id reuse.
    """
    if not isinstance(payload, dict):
        raise SettingsValidationError("Request body must be a JSON object")

    allowed_top_level = (
        LEGACY_TOP_LEVEL_FIELDS if "webhook" in payload else TOP_LEVEL_FIELDS
    )
    unknown = set(payload) - allowed_top_level
    if unknown:
        raise _unknown_field_error("request", unknown)

    if "webhook" in payload:
        if "webhooks" in payload or "webhook_delivery" in payload:
            raise SettingsValidationError(
                "webhook cannot be combined with webhooks or webhook_delivery"
            )
        for field in ("port", "boot", "webhook"):
            if field not in payload:
                raise SettingsValidationError(
                    f"Missing required field: {field}"
                )
        revision = payload.get("revision")
        if "revision" in payload and not _is_int(revision):
            raise SettingsValidationError("revision must be an integer")
        legacy = _validate_legacy_webhook(payload["webhook"])
        normalized = {
            "port": _validate_port(payload["port"]),
            "boot": _validate_boot(payload["boot"]),
            "webhook_delivery": legacy["webhook_delivery"],
            "webhooks": [legacy["webhook"]],
            "_legacy_shim": True,
        }
        if "revision" in payload:
            normalized["revision"] = revision
        return normalized

    for field in REQUIRED_TOP_LEVEL_FIELDS:
        if field not in payload:
            raise SettingsValidationError(f"Missing required field: {field}")

    revision = payload.get("revision")
    if "revision" in payload and not _is_int(revision):
        raise SettingsValidationError("revision must be an integer")

    normalized = {
        "port": _validate_port(payload["port"]),
        "boot": _validate_boot(payload["boot"]),
        "webhook_delivery": _validate_delivery(payload["webhook_delivery"]),
        "webhooks": _validate_webhooks(
            payload["webhooks"], check_secret_length=check_secret_length
        ),
    }
    if "revision" in payload:
        normalized["revision"] = revision
    return normalized


def _validate_port(value) -> int:
    if not is_valid_port(value):
        raise SettingsValidationError(
            f"port must be an integer between {PORT_MIN} and {PORT_MAX}"
        )
    return value


def _validate_boot(value) -> bool:
    if not isinstance(value, bool):
        raise SettingsValidationError("boot must be a boolean")
    return value


def validate_business_rules(writable: dict):
    """Business rules that are not schema errors (HTTP 400)."""
    webhooks = writable["webhooks"]
    seen_keywords = {}
    catch_all_index = None
    for index, webhook in enumerate(webhooks):
        prefix = f"webhooks[{index}]"
        if has_target_credentials(webhook["url"]):
            raise SettingsRuleError(
                f"{prefix}.url must not contain credentials"
            )
        if webhook["enabled"] and not is_valid_target(webhook["url"]):
            raise SettingsRuleError(
                f"{prefix}.url must be a valid http(s) URL when "
                f"{prefix}.enabled is true"
            )
        keyword = webhook["keyword"]
        if not keyword:
            if catch_all_index is not None:
                raise SettingsRuleError(
                    "Only one catch-all Webhook (empty keyword) is allowed; "
                    f"{prefix} duplicates webhooks[{catch_all_index}]"
                )
            catch_all_index = index
            continue
        folded = keyword.casefold()
        if folded in seen_keywords:
            raise SettingsRuleError(
                f"Duplicate Webhook keyword: {keyword} "
                f"({prefix} duplicates webhooks[{seen_keywords[folded]}])"
            )
        seen_keywords[folded] = index


def validate_merged_settings(settings: dict):
    """Re-validate a merged Settings object before persisting it.

    The stored secret is type-checked but not length-checked: the 256-character
    cap belongs to a secret being written, so an old over-long value must not
    block a write that leaves the secret alone.
    """
    if not isinstance(settings.get("permissions", False), bool):
        raise SettingsValidationError("permissions must be a boolean")
    webhooks = settings.get("webhooks")
    if not isinstance(webhooks, list):
        raise SettingsValidationError("webhooks must be a list")
    validate_settings_payload(
        {
            "port": settings.get("port"),
            "boot": settings.get("boot"),
            "webhook_delivery": {
                field: (settings.get("webhook_delivery") or {}).get(field)
                for field in DELIVERY_FIELDS
            },
            "webhooks": [
                {
                    key: value
                    for key, value in webhook.items()
                    if key in WEBHOOK_ENTRY_FIELDS
                }
                for webhook in webhooks
            ],
        },
        check_secret_length=False,
    )

## API shape

def writable_settings(settings: dict) -> dict:
    """Return only the writable subset, with every secret masked.

    Retry values are normalized the same way the dispatcher reads them, so an
    invalid value stored by hand is reported as the constant actually in use.
    """
    delivery = normalize_webhook_delivery(
        settings.get("webhook_delivery")
    )
    raw_webhooks = settings.get("webhooks")
    entries = []
    if isinstance(raw_webhooks, list):
        for index, raw_entry in enumerate(raw_webhooks):
            entry = normalize_webhook_entry(raw_entry, index)
            entries.append({
                "id": entry["id"],
                "name": entry["name"],
                "enabled": entry["enabled"],
                "url": entry["url"],
                "secret_set": bool(entry["secret"]),
                "keyword": entry["keyword"],
                "strip_prefix": entry["strip_prefix"],
                "allowed_senders": list(entry["allowed_senders"]),
            })
    return {
        "port": settings.get("port", DEFAULT_PORT),
        "boot": settings.get("boot", DEFAULT_BOOT),
        "webhook_delivery": {
            "timeout": delivery["timeout"],
            "max_attempts": delivery["max_attempts"],
            "backoff": list(delivery["backoff"]),
            "capacity": delivery["capacity"],
        },
        "webhooks": entries,
    }

## Writes

# Serialises read-modify-write inside this process (the API and the UI are
# separate processes; that cross-process window is accepted and documented).
_write_lock = threading.Lock()


def _existing_webhook_entries(settings: dict) -> dict:
    raw = settings.get("webhooks")
    if not isinstance(raw, list):
        return {}
    entries = {}
    for index, entry in enumerate(raw):
        if isinstance(entry, dict):
            normalized = normalize_webhook_entry(entry, index)
            entries[normalized["id"]] = normalized
    return entries


def apply_writable_settings(settings: dict, writable: dict) -> dict:
    """Replace the writable subset, preserving internal and unknown fields.

    The secret follows sentinel semantics: absent from an entry keeps that
    Webhook's stored secret, so this function only writes it when the payload
    carried it. Unknown fields are preserved per Webhook id.
    """
    updated = dict(settings)
    updated.pop("webhook", None)
    updated["port"] = writable["port"]
    updated["boot"] = writable["boot"]

    existing_delivery = updated.get("webhook_delivery")
    delivery = (
        dict(existing_delivery)
        if isinstance(existing_delivery, dict)
        else {}
    )
    incoming_delivery = writable["webhook_delivery"]
    for field in DELIVERY_FIELDS:
        delivery[field] = incoming_delivery[field]
    delivery["backoff"] = list(incoming_delivery["backoff"])
    updated["webhook_delivery"] = delivery

    existing = _existing_webhook_entries(updated)
    previous_raw = {}
    if isinstance(updated.get("webhooks"), list):
        for index, entry in enumerate(updated["webhooks"]):
            if isinstance(entry, dict):
                normalized = normalize_webhook_entry(entry, index)
                previous_raw[normalized["id"]] = entry
    entries = []
    for incoming in writable["webhooks"]:
        webhook_id = incoming.get("id")
        if webhook_id:
            merged = dict(previous_raw.get(webhook_id, {}))
        else:
            merged = {}
        for field in (
            "name", "enabled", "url", "keyword", "strip_prefix",
            "allowed_senders",
        ):
            if field in incoming:
                merged[field] = (
                    list(incoming[field])
                    if field == "allowed_senders"
                    else incoming[field]
                )
        if "secret" in incoming:
            merged["secret"] = incoming["secret"]
        elif webhook_id and webhook_id in existing:
            merged["secret"] = existing[webhook_id]["secret"]
        else:
            merged.setdefault("secret", "")
        if webhook_id:
            merged["id"] = webhook_id
        else:
            merged["id"] = _new_unique_id(existing, entries)
        entries.append(merged)
    updated["webhooks"] = entries
    return updated


def _new_unique_id(existing: dict, entries: list) -> str:
    used = set(existing)
    used.update(entry["id"] for entry in entries)
    webhook_id = new_webhook_id()
    while webhook_id in used:
        webhook_id = new_webhook_id()
    return webhook_id


def merge_local_settings(current: dict, form: dict) -> dict:
    """Overlay the fields the on-device form owns on freshly read Settings.

    Fields the form does not own keep the value that was just read: the
    delivery policy, secrets the form left untouched, and every internal or
    unknown on-disk field. A full `webhooks` list replaces the list by id, so
    removing a card removes that Webhook.
    """
    if not isinstance(form, dict):
        raise SettingsValidationError("Request body must be a JSON object")

    unknown = set(form) - LEGACY_TOP_LEVEL_FIELDS
    if unknown:
        raise _unknown_field_error("request", unknown)

    fresh = writable_settings(current)
    merged = {
        "port": fresh["port"],
        "boot": fresh["boot"],
        "webhook_delivery": {
            field: (
                list(fresh["webhook_delivery"][field])
                if field == "backoff"
                else fresh["webhook_delivery"][field]
            )
            for field in DELIVERY_FIELDS
        },
        "webhooks": [
            {
                key: value
                for key, value in entry.items()
                if key != "secret_set"
            }
            for entry in fresh["webhooks"]
        ],
    }
    for field in ("port", "boot"):
        if field in form:
            merged[field] = form[field]
    if "revision" in form:
        merged["revision"] = form["revision"]
    if "webhook_delivery" in form:
        merged["webhook_delivery"] = form["webhook_delivery"]
    if "webhooks" in form:
        form_webhooks = form["webhooks"]
        if not isinstance(form_webhooks, list):
            raise SettingsValidationError("webhooks must be a list")
        fresh_by_id = {
            entry["id"]: {
                key: value
                for key, value in entry.items()
                if key != "secret_set"
            }
            for entry in fresh["webhooks"]
        }
        incoming = []
        for entry in form_webhooks:
            if not isinstance(entry, dict):
                raise SettingsValidationError(
                    "webhooks entries must be objects"
                )
            base = fresh_by_id.get(entry.get("id"), {})
            merged_entry = {**base, **entry}
            incoming.append(merged_entry)
        merged["webhooks"] = incoming
    return merged


def _store_writable(
    config_path: str,
    writable: dict,
    expected_revision: int | None,
    permissions: bool | None = None,
    current: dict | None = None,
) -> dict:
    """Validate and persist a normalized writable subset.

    The caller must hold `_write_lock`, so the read-merge-write stays in one
    process-local critical section.
    """
    writable = dict(writable)
    writable.pop("_legacy_shim", None)
    if current is None:
        current = load_settings(config_path)
    if expected_revision is None:
        expected_revision = writable.get("revision")
    if (
        expected_revision is not None
        and expected_revision != get_revision(current)
    ):
        raise SettingsRevisionConflict(
            expected_revision, get_revision(current)
        )

    existing_ids = set(_existing_webhook_entries(current))
    for entry in writable["webhooks"]:
        webhook_id = entry.get("id")
        if webhook_id and webhook_id not in existing_ids:
            raise SettingsValidationError(f"Unknown Webhook id: {webhook_id}")
    used_ids = set(existing_ids)
    for entry in writable["webhooks"]:
        if not entry.get("id"):
            webhook_id = new_webhook_id()
            while webhook_id in used_ids:
                webhook_id = new_webhook_id()
            entry["id"] = webhook_id
        used_ids.add(entry["id"])

    validate_business_rules(writable)
    merged = apply_writable_settings(current, writable)
    if permissions is not None:
        merged["permissions"] = permissions
    validate_merged_settings(merged)
    merged["revision"] = get_revision(current) + 1
    atomic_write_json(config_path, merged)
    return merged


def save_settings(config_path: str, payload, expected_revision: int | None = None) -> dict:
    """Validated read-merge-write of the writable Settings subset.

    `expected_revision` falls back to the payload's `revision` when omitted.
    Order: schema/range (422) -> Revision (409) -> business rule (400) -> write.
    On any error the persisted object is untouched and no temporary file is
    left behind.
    """
    writable = validate_settings_payload(payload)
    with _write_lock:
        current = load_settings(config_path)
        if writable.pop("_legacy_shim", False):
            existing = list(_existing_webhook_entries(current))
            if existing:
                writable["webhooks"][0]["id"] = existing[0]
        return _store_writable(
            config_path, writable, expected_revision, current=current
        )


def save_local_settings(
    config_path: str, form: dict, expected_revision: int | None = None
) -> dict:
    """Save on-device fields over a fresh read of Settings.

    `form` carries only the fields the screen owns (port, boot, and the full
    Webhook list), plus internal fields owned by the permission flow.
    Everything else keeps its freshly read value, so a remote change is not
    undone and the Revision is bumped rather than reset. Validation is the
    same one the API uses.
    """
    permissions = None
    if isinstance(form, dict) and "permissions" in form:
        permissions = form["permissions"]
        if not isinstance(permissions, bool):
            raise SettingsValidationError("permissions must be a boolean")
        form = {
            field: value for field, value in form.items()
            if field != "permissions"
        }
    with _write_lock:
        current = load_settings(config_path)
        writable = validate_settings_payload(
            merge_local_settings(current, form)
        )
        return _store_writable(
            config_path, writable, expected_revision, permissions,
            current=current,
        )


def atomic_write_json(path: str, data):
    """Write JSON via a temporary file in the same directory, then replace."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    file_descriptor, tmp_path = tempfile.mkstemp(
        prefix="config.",
        suffix=".tmp",
        dir=directory or ".",
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as tmp_file:
            json.dump(data, tmp_file)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
