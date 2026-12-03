""" Inbound SMS webhook delivery.

This module is deliberately free of Kivy, jnius and Android imports so the
payload contract, signing and outbox behaviour can be tested on any platform.
"""

import hashlib
import hmac
import json
import os
import re
import threading
import time
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timezone
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import ParseResult, urlparse, urlunparse

from services.config import __version__

# Public contract values
EVENT_INBOUND = "sms.received"
EVENT_TEST = "webhook.test"

_WEBHOOK_URL_IN_ERROR = re.compile(r"https?://[^\s]+", re.IGNORECASE)
_INVALID_TARGET_ERROR = (
    "Webhook target must be a valid http(s) URL without credentials"
)
VALID_TARGET_SCHEMES = ("http", "https")

# Webhook routing values
LEGACY_WEBHOOK_ID = "wh_legacy"
MAX_WEBHOOKS = 20
KEYWORD_MAX_LENGTH = 32
NAME_MAX_LENGTH = 64
ALLOWED_SENDERS_MAX = 100
SENDER_MAX_LENGTH = 64
_KEYWORD_PATTERN = re.compile(r"^#?[A-Za-z0-9][A-Za-z0-9_-]*$")

STRIP_NONE = "none"
STRIP_KEYWORD = "keyword"
STRIP_KEYWORD_AND_SEPARATOR = "keyword_and_separator"
STRIP_MODES = (STRIP_NONE, STRIP_KEYWORD, STRIP_KEYWORD_AND_SEPARATOR)
DEFAULT_STRIP_MODE = STRIP_KEYWORD_AND_SEPARATOR

# Delivery semantics (see docs/adr/0001-inbound-sms-webhook.md)
DEFAULT_TIMEOUT = 10
DEFAULT_BACKOFF = (5, 30)
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_CAPACITY = 100

# Live Settings ranges, shared with the API validator in settingsSvc.
TIMEOUT_MIN = 1
TIMEOUT_MAX = 60
MAX_ATTEMPTS_MIN = 1
MAX_ATTEMPTS_MAX = 50
BACKOFF_MIN_COUNT = 1
BACKOFF_MAX_COUNT = 8
BACKOFF_MAX_SECONDS = 3600
CAPACITY_MIN = 10
CAPACITY_MAX = 5000

## Config

def default_webhook_delivery() -> dict:
    """The dispatcher-owned retry policy shared by every Webhook."""
    return {
        "timeout": DEFAULT_TIMEOUT,
        "max_attempts": DEFAULT_MAX_ATTEMPTS,
        "backoff": list(DEFAULT_BACKOFF),
        "capacity": DEFAULT_CAPACITY,
    }

def default_webhook_entry() -> dict:
    """A new, disabled Webhook entry before Settings assigns it an id."""
    return {
        "id": "",
        "name": "",
        "enabled": False,
        "url": "",
        "secret": "",
        "keyword": "",
        "strip_prefix": DEFAULT_STRIP_MODE,
        "allowed_senders": [],
    }

def new_webhook_id() -> str:
    return f"wh_{uuid.uuid4().hex[:8]}"

def _fallback_webhook_id(index: int, url) -> str:
    """A stable id for a hand-written entry that has none."""
    seed = f"{index}|{url if isinstance(url, str) else ''}"
    return "wh_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]

def _int_setting(value, default: int, low: int, high: int) -> int:
    """Return `value` when it is an in-range JSON integer, else `default`."""
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and low <= value <= high
    ):
        return value
    return default

def _backoff_setting(value) -> list:
    if not isinstance(value, list) or not (
        BACKOFF_MIN_COUNT <= len(value) <= BACKOFF_MAX_COUNT
    ):
        return list(DEFAULT_BACKOFF)
    normalized = []
    for wait_for in value:
        if (
            not isinstance(wait_for, int)
            or isinstance(wait_for, bool)
            or wait_for < 1
            or wait_for > BACKOFF_MAX_SECONDS
        ):
            return list(DEFAULT_BACKOFF)
        normalized.append(wait_for)
    return normalized

def normalize_webhook_delivery(
    raw: dict | None, fallback: dict | None = None, *,
    keep_unknown: bool = False,
) -> dict:
    """Normalize the shared delivery policy, falling back to the constants.

    A missing or invalid retry value must never crash the dispatcher; the
    value simply behaves as the constant it replaced.
    """
    config = default_webhook_delivery()
    source = raw if isinstance(raw, dict) else None
    if source is None and isinstance(fallback, dict):
        source = fallback
    if source is not None:
        config["timeout"] = _int_setting(
            source.get("timeout"), DEFAULT_TIMEOUT, TIMEOUT_MIN, TIMEOUT_MAX
        )
        config["max_attempts"] = _int_setting(
            source.get("max_attempts"),
            DEFAULT_MAX_ATTEMPTS,
            MAX_ATTEMPTS_MIN,
            MAX_ATTEMPTS_MAX,
        )
        config["backoff"] = _backoff_setting(source.get("backoff"))
        config["capacity"] = _int_setting(
            source.get("capacity"), DEFAULT_CAPACITY, CAPACITY_MIN, CAPACITY_MAX
        )
    if keep_unknown and source is not None:
        preserved = dict(source)
        preserved.update(config)
        return preserved
    return config

def normalize_allowed_senders(value) -> list:
    if not isinstance(value, list):
        return []
    normalized = []
    seen = set()
    for item in value:
        if not isinstance(item, str):
            continue
        sender = item.strip()
        if not sender or len(sender) > SENDER_MAX_LENGTH:
            continue
        key = normalize_sender(sender)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(sender)
        if len(normalized) >= ALLOWED_SENDERS_MAX:
            break
    return normalized

def normalize_keyword(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()

def normalize_strip_prefix(value) -> str:
    if isinstance(value, str) and value in STRIP_MODES:
        return value
    return DEFAULT_STRIP_MODE

def is_valid_keyword(value) -> bool:
    if not isinstance(value, str):
        return False
    keyword = value.strip()
    if not keyword:
        return True
    return (
        len(keyword) <= KEYWORD_MAX_LENGTH
        and bool(_KEYWORD_PATTERN.match(keyword))
    )

def normalize_webhook_entry(
    raw: dict | None, index: int = 0, *, keep_unknown: bool = False
) -> dict:
    """Normalize one Webhook entry without validating it for a write."""
    source = raw if isinstance(raw, dict) else {}
    entry = dict(source) if keep_unknown else {}
    entry.update({
        "id": (
            source.get("id").strip()
            if isinstance(source.get("id"), str) and source.get("id").strip()
            else _fallback_webhook_id(index, source.get("url"))
        ),
        "name": (
            source.get("name").strip()
            if isinstance(source.get("name"), str)
            else ""
        ),
        "enabled": bool(source.get("enabled", False)),
        "url": (
            source.get("url").strip()
            if isinstance(source.get("url"), str)
            else ""
        ),
        "secret": (
            source.get("secret")
            if isinstance(source.get("secret"), str)
            else ""
        ),
        "keyword": normalize_keyword(source.get("keyword")),
        "strip_prefix": normalize_strip_prefix(source.get("strip_prefix")),
        "allowed_senders": normalize_allowed_senders(
            source.get("allowed_senders")
        ),
    })
    return entry

def _legacy_entry(legacy: dict) -> dict:
    return normalize_webhook_entry({
        "id": LEGACY_WEBHOOK_ID,
        "enabled": legacy.get("enabled", False),
        "url": legacy.get("url", ""),
        "secret": legacy.get("secret", ""),
        "keyword": "",
        "strip_prefix": DEFAULT_STRIP_MODE,
        "allowed_senders": [],
    })

def normalize_app_webhook_config(app_config, fallback=None) -> dict:
    """Read either Settings shape and return Webhooks plus delivery policy.

    The new `webhooks` array wins when both shapes are present. The legacy
    single `webhook` object is migrated to one entry and still supplies the
    retry policy when `webhook_delivery` is absent.
    """
    raw = app_config if isinstance(app_config, dict) else {}
    if not raw and isinstance(fallback, dict):
        raw = fallback
    legacy = raw.get("webhook")

    if isinstance(raw.get("webhooks"), list):
        webhooks = [
            normalize_webhook_entry(entry, index)
            for index, entry in enumerate(raw["webhooks"])
        ]
        delivery_raw = raw.get("webhook_delivery")
        if not isinstance(delivery_raw, dict) and isinstance(legacy, dict):
            delivery_raw = legacy
        delivery = normalize_webhook_delivery(delivery_raw)
        return {"webhooks": webhooks, "webhook_delivery": delivery}

    if isinstance(legacy, dict):
        return {
            "webhooks": [_legacy_entry(legacy)],
            "webhook_delivery": normalize_webhook_delivery(legacy),
        }

    return {
        "webhooks": [],
        "webhook_delivery": normalize_webhook_delivery(
            raw.get("webhook_delivery")
        ),
    }

def get_webhook_runtime_config(
    config_path: str, fallback: dict | None = None
) -> dict:
    """Read the live Webhook configuration from the app config file.

    ``fallback`` is used only when the config file is absent, such as before
    the on-device Settings screen has written it for the first time. An
    unreadable or malformed file keeps dispatcher-owned defaults.
    """
    if not config_path:
        return normalize_app_webhook_config(fallback)
    try:
        with open(config_path, "r", encoding="utf-8") as cf:
            app_config = json.load(cf)
    except FileNotFoundError:
        return normalize_app_webhook_config(fallback)
    except Exception:
        return normalize_app_webhook_config(None)
    if not isinstance(app_config, dict):
        return normalize_app_webhook_config(None)
    return normalize_app_webhook_config(app_config)

def _parse_target(url: str) -> ParseResult | None:
    if not isinstance(url, str):
        return None
    try:
        return urlparse(url.strip())
    except ValueError:
        return None


def _parsed_has_credentials(parsed: ParseResult) -> bool:
    return parsed.username is not None or parsed.password is not None


def _malformed_authority_has_credentials(url: str) -> bool:
    """Detect userinfo even when urlparse rejects the authority."""
    scheme, separator, remainder = url.strip().partition("://")
    if not separator or scheme.lower() not in VALID_TARGET_SCHEMES:
        return False
    for delimiter in ("/", "?", "#"):
        remainder = remainder.split(delimiter, 1)[0]
    return "@" in remainder


def has_target_credentials(url: str) -> bool:
    """Whether an HTTP(S) target carries URL userinfo, even an empty value."""
    parsed = _parse_target(url)
    if parsed is not None:
        return _parsed_has_credentials(parsed)
    return isinstance(url, str) and _malformed_authority_has_credentials(url)


def redact_target_credentials(url: str) -> str:
    """Return a display-safe target without echoing URL userinfo.

    The persisted value is not changed. A malformed value is omitted rather
    than risking the echo of credentials that cannot be parsed reliably.
    """
    parsed = _parse_target(url)
    if parsed is None:
        return ""
    if not _parsed_has_credentials(parsed):
        return url
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunparse(parsed._replace(netloc=netloc))


def target_host(url: str) -> str | None:
    """Return only the parsed host, never userinfo, path, query, or fragment."""
    parsed = _parse_target(url)
    if parsed is None:
        return None
    try:
        return parsed.hostname
    except ValueError:
        return None


def is_valid_target(url: str) -> bool:
    parsed = _parse_target(url)
    if (
        parsed is None
        or parsed.scheme not in VALID_TARGET_SCHEMES
        or _parsed_has_credentials(parsed)
    ):
        return False
    try:
        if not parsed.hostname:
            return False
        parsed.port  # raises ValueError for a non-numeric or out-of-range port
    except ValueError:
        return False
    return True

## Routing

def normalize_sender(value) -> str:
    """Normalize a sender for allowlist comparison.

    Numeric senders compare by digits only, so `+1 (555) 123-4567` matches
    `15551234567`. Alphanumeric sender IDs compare case-insensitively.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    compact = re.sub(r"[\s\-().]", "", text)
    if compact.startswith("+"):
        compact = compact[1:]
    if compact.isdigit():
        return compact
    return text.casefold()

def sender_allowed(sender, allowed_senders) -> bool:
    """An empty list allows every sender; otherwise the list is exhaustive."""
    if not allowed_senders:
        return True
    normalized = normalize_sender(sender)
    return any(
        normalize_sender(allowed) == normalized
        for allowed in allowed_senders
    )

def keyword_matches(text: str, keyword: str) -> str | None:
    """Return the message with leading whitespace if `keyword` routes it.

    The keyword must be at the start (after optional whitespace) and be
    followed by `:`, whitespace, or the end of the message, so `#sales` does
    not match `#salesforce`.
    """
    if not isinstance(text, str) or not keyword:
        return None
    candidate = text.lstrip()
    if not candidate.casefold().startswith(keyword.casefold()):
        return None
    rest = candidate[len(keyword):]
    if rest and rest[0] != ":" and not rest[0].isspace():
        return None
    return candidate

def strip_route_prefix(text: str, keyword: str, mode: str) -> str:
    """Remove the route keyword according to the Webhook's strip mode.

    `keyword` keeps the separator exactly as the sender wrote it; only
    `keyword_and_separator` removes one separator character and at most one
    following space. The rest of the message whitespace is preserved.
    """
    if mode == STRIP_NONE:
        return text
    candidate = text.lstrip()
    rest = candidate[len(keyword):]
    if mode == STRIP_KEYWORD:
        return rest
    if rest[:1] == ":":
        rest = rest[1:]
    elif rest[:1] and rest[0].isspace():
        rest = rest[1:]
    if rest[:1] == " ":
        rest = rest[1:]
    return rest

def route_inbound(text: str, webhooks) -> tuple | None:
    """Choose the one enabled Webhook for an Inbound SMS.

    With exactly one enabled Webhook, keyword routing and stripping are
    ignored, as if the feature did not exist. With two or more, the unique
    keyword match wins, then the single catch-all (empty keyword).
    """
    enabled = [
        webhook for webhook in webhooks or [] if webhook.get("enabled")
    ]
    if len(enabled) == 1:
        return enabled[0], text
    for webhook in enabled:
        keyword = webhook.get("keyword") or ""
        if keyword and keyword_matches(text, keyword) is not None:
            return (
                webhook,
                strip_route_prefix(text, keyword, webhook["strip_prefix"]),
            )
    for webhook in enabled:
        if not (webhook.get("keyword") or ""):
            return webhook, text
    return None

## Payload

def iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")

def iso_from_millis(timestamp_ms) -> str | None:
    if not isinstance(timestamp_ms, (int, float)) or timestamp_ms <= 0:
        return None
    return datetime.fromtimestamp(
        timestamp_ms / 1000, tz=timezone.utc
    ).isoformat(timespec="seconds")

def iso_from_millis_local(timestamp_ms) -> str | None:
    if not isinstance(timestamp_ms, (int, float)) or timestamp_ms <= 0:
        return None
    return datetime.fromtimestamp(
        timestamp_ms / 1000
    ).astimezone().isoformat(timespec="seconds")

def build_inbound_payload(message: dict, text: str | None = None) -> dict:
    """Turn a stored inbound message into the public webhook payload.

    `message` is what the Android receiver wrote to the inbox spool. The sender
    is kept verbatim because it may be an alphanumeric sender ID. `text`
    overrides the routed text after prefix stripping.
    """
    payload = {
        "event": EVENT_INBOUND,
        "delivery_id": str(uuid.uuid4()),
        "received_at": (
            iso_from_millis_local(message.get("received_at_ms")) or iso_now()
        ),
        "sent_at": iso_from_millis(message.get("sent_at_ms")),
        "from": message.get("from") or "unknown",
        "text": text if text is not None else (message.get("text") or ""),
        "parts": int(message.get("parts") or 1),
    }
    sim = {}
    subscription_id = message.get("subscription_id")
    if isinstance(subscription_id, int) and subscription_id >= 0:
        sim["subscription_id"] = subscription_id
    slot = message.get("slot")
    if isinstance(slot, int) and slot >= 0:
        sim["slot"] = slot
    if sim:
        payload["sim"] = sim
    return payload

def build_test_payload() -> dict:
    return {
        "event": EVENT_TEST,
        "delivery_id": str(uuid.uuid4()),
        "sent_at": iso_now(),
    }

def encode_payload(payload: dict) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")

## Signing / HTTP

def sign_body(secret: str, body: bytes) -> str | None:
    if not secret:
        return None
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"

def build_headers(
    payload: dict, body: bytes, secret: str = "",
    webhook_id: str | None = None,
) -> dict:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"OpenSMS/{__version__}",
        "X-OpenSMS-Event": payload["event"],
        "X-OpenSMS-Delivery": payload["delivery_id"],
    }
    if webhook_id:
        headers["X-OpenSMS-Webhook-Id"] = webhook_id
    signature = sign_body(secret, body)
    if signature:
        headers["X-OpenSMS-Signature"] = signature
    return headers

class _NoRedirect(urlrequest.HTTPRedirectHandler):
    """Treat 3xx as failures: a redirected POST must not count as delivered."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urlrequest.build_opener(_NoRedirect())

def post_json(url: str, body: bytes, headers: dict, timeout: float) -> tuple:
    """POST once. Returns (ok, http_status, error_message)."""
    if not is_valid_target(url):
        return False, None, _INVALID_TARGET_ERROR
    try:
        req = urlrequest.Request(url, data=body, headers=headers, method="POST")
    except Exception as exc:
        return False, None, str(exc) or exc.__class__.__name__
    try:
        with _opener.open(req, timeout=timeout) as resp:
            resp.read()
            status = getattr(resp, "status", resp.getcode())
        return (200 <= int(status) < 300), int(status), None
    except urlerror.HTTPError as exc:
        try:
            exc.read()
        except Exception:
            pass
        return False, int(exc.code), f"HTTP {exc.code}"
    except Exception as exc:
        return False, None, str(exc) or exc.__class__.__name__

## Files

def _atomic_write(path: str, text: str):
    tmp_path = f"{path}.tmp"
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(tmp_path, "w", encoding="utf-8") as tf:
        tf.write(text)
    os.replace(tmp_path, path)

def read_webhook_statuses(status_path: str) -> dict:
    """Return every Webhook's last Delivery status, keyed by Webhook id.

    The legacy single-object file is returned under the migrated id, so an
    upgrade does not lose the last-delivery display.
    """
    try:
        with open(status_path, "r", encoding="utf-8") as sf:
            status = json.load(sf)
    except Exception:
        return {}
    if not isinstance(status, dict):
        return {}
    statuses = status.get("webhooks")
    if isinstance(statuses, dict):
        return {
            key: value
            for key, value in statuses.items()
            if isinstance(value, dict)
        }
    return {LEGACY_WEBHOOK_ID: status}

def read_webhook_status(
    status_path: str, webhook_id: str | None = None
) -> dict | None:
    statuses = read_webhook_statuses(status_path)
    if webhook_id is None:
        return statuses.get(LEGACY_WEBHOOK_ID)
    return statuses.get(webhook_id)

def write_webhook_status(status_path: str, webhook_id: str, payload: dict):
    statuses = read_webhook_statuses(status_path)
    statuses[webhook_id] = payload
    _atomic_write(
        status_path,
        json.dumps({"webhooks": statuses}, ensure_ascii=False),
    )

def remove_webhook_status(status_path: str, webhook_id: str):
    statuses = read_webhook_statuses(status_path)
    if statuses.pop(webhook_id, None) is not None:
        _atomic_write(
            status_path,
            json.dumps({"webhooks": statuses}, ensure_ascii=False),
        )

def prune_webhook_statuses(status_path: str, valid_ids) -> None:
    statuses = read_webhook_statuses(status_path)
    valid = set(valid_ids)
    pruned = {
        key: value for key, value in statuses.items() if key in valid
    }
    if pruned != statuses:
        _atomic_write(
            status_path,
            json.dumps({"webhooks": pruned}, ensure_ascii=False),
        )

def scrub_webhook_error(error: str) -> str:
    """Remove credentialed target URLs from human-readable delivery errors."""
    def replace(match: re.Match[str]) -> str:
        target = match.group(0)
        if has_target_credentials(target):
            return "<webhook target>"
        return target

    return _WEBHOOK_URL_IN_ERROR.sub(replace, error)


def format_webhook_status(status: dict | None) -> str:
    if not status:
        return "No deliveries yet"
    when = status.get("at", "")
    if status.get("ok"):
        return f"Last delivery: delivered (HTTP {status.get('http_status')}) at {when}"
    error = status.get("error") or "failed"
    if isinstance(error, str):
        error = scrub_webhook_error(error)
    if error == "webhook disabled":
        return f"Last delivery: not sent (webhook disabled) at {when}"
    attempts = status.get("attempts", 0)
    return f"Last delivery: failed after {attempts} attempt(s) at {when} ({error})"

def _remove_quietly(path: str):
    try:
        os.remove(path)
    except OSError:
        pass

def claim_inbox_messages(inbox_dir: str) -> list:
    """Claim spooled inbound messages so they can be forwarded durably.

    The Android receiver writes one JSON file per SMS, then renames it into
    place. Each returned item has a `path` (renamed to `.processing`) and the
    parsed `message`. Acknowledge with `ack_inbox_message` only after the
    message is durably in the Outbox, so a crash leaves it to be claimed again.
    """
    if not os.path.isdir(inbox_dir):
        return []
    claimed = []
    for name in sorted(os.listdir(inbox_dir)):
        if not (name.endswith(".json") or name.endswith(".processing")):
            continue
        path = os.path.join(inbox_dir, name)
        if name.endswith(".json"):
            processing_path = f"{path}.processing"
            try:
                os.replace(path, processing_path)
            except OSError:
                continue
            path = processing_path
        try:
            with open(path, "r", encoding="utf-8") as message_file:
                message = json.load(message_file)
        except Exception:
            _remove_quietly(path)
            continue
        if isinstance(message, dict):
            claimed.append({"path": path, "message": message})
        else:
            _remove_quietly(path)
    return claimed

def ack_inbox_message(path: str):
    _remove_quietly(path)

## Dispatcher

class WebhookDispatcher:
    """Single worker that delivers Outbox records in per-Webhook FIFO lanes."""

    def __init__(
        self,
        config_path: str,
        outbox_path: str,
        status_path: str,
        log=None,
        timeout: float | None = None,
        backoff: tuple | None = None,
        max_attempts: int | None = None,
        capacity: int | None = None,
    ):
        # `None` means "read the live Settings value on each use"; an explicit
        # value is a test override and always wins, as it did before.
        self.config_path = config_path
        self.outbox_path = outbox_path
        self.status_path = status_path
        self._timeout_override = timeout
        self._backoff_override = (
            tuple(backoff) if backoff is not None else None
        )
        self._max_attempts_override = (
            max(1, int(max_attempts)) if max_attempts is not None else None
        )
        self._capacity_override = (
            max(1, int(capacity)) if capacity is not None else None
        )
        self.log = log or (lambda message: None)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._outbox: OrderedDict = OrderedDict()
        self._lanes: OrderedDict = OrderedDict()
        self._last_reconcile = 0.0
        self._load_outbox()
        self._thread = threading.Thread(
            target=self._run,
            name="webhook-outbox",
            daemon=True,
        )
        self._thread.start()

    ## Live Settings

    @staticmethod
    def _override_or_live(override, live_value):
        """An explicit constructor override always wins over live Settings."""
        return live_value if override is None else override

    def _timeout_for(self, delivery: dict) -> float:
        return self._override_or_live(
            self._timeout_override, delivery["timeout"]
        )

    def _backoff_for(self, delivery: dict) -> tuple:
        return self._override_or_live(
            self._backoff_override, tuple(delivery["backoff"])
        )

    def _max_attempts_for(self, delivery: dict) -> int:
        return self._override_or_live(
            self._max_attempts_override, delivery["max_attempts"]
        )

    def _capacity_for(self, delivery: dict) -> int:
        return self._override_or_live(
            self._capacity_override, delivery["capacity"]
        )

    ## Outbox

    def _load_outbox(self):
        try:
            with open(self.outbox_path, "r", encoding="utf-8") as of:
                records = json.load(of)
        except Exception:
            records = []
        if not isinstance(records, list):
            return
        for record in records:
            if not isinstance(record, dict):
                continue
            delivery_id = record.get("delivery_id")
            payload = record.get("payload")
            url = record.get("url")
            if not delivery_id or not isinstance(payload, dict) or not url:
                continue
            webhook_id = record.get("webhook_id")
            if not isinstance(webhook_id, str) or not webhook_id:
                # Records persisted before multi-Webhook routing used the
                # single migrated Webhook and its live secret.
                webhook_id = LEGACY_WEBHOOK_ID
            record["webhook_id"] = webhook_id
            try:
                record["attempts"] = max(0, int(record.get("attempts") or 0))
            except (TypeError, ValueError):
                record["attempts"] = 0
            try:
                record["next_attempt_at"] = float(
                    record.get("next_attempt_at") or 0
                )
            except (TypeError, ValueError):
                record["next_attempt_at"] = 0
            self._outbox[delivery_id] = record
            self._lanes.setdefault(webhook_id, deque()).append(delivery_id)

    def _persist_outbox(self):
        _atomic_write(
            self.outbox_path,
            json.dumps(list(self._outbox.values()), ensure_ascii=False),
        )

    def _drop_oldest_locked(self):
        dropped_id, dropped = self._outbox.popitem(last=False)
        webhook_id = dropped.get("webhook_id")
        lane = self._lanes.get(webhook_id)
        if lane is not None:
            try:
                lane.remove(dropped_id)
            except ValueError:
                pass
            if not lane:
                self._lanes.pop(webhook_id, None)
        self.log(
            f"Webhook outbox full, dropped {dropped.get('event')} "
            f"{dropped_id}"
        )

    def _remove_record_locked(self, delivery_id: str) -> dict | None:
        record = self._outbox.pop(delivery_id, None)
        if record is None:
            return None
        webhook_id = record.get("webhook_id")
        lane = self._lanes.get(webhook_id)
        if lane is not None:
            try:
                lane.remove(delivery_id)
            except ValueError:
                pass
            if not lane:
                self._lanes.pop(webhook_id, None)
        return record

    ## Public API

    def enqueue(self, payload: dict) -> list:
        """Route an Inbound SMS and persist one delivery per matching Webhook.

        Returns the delivery ids that were queued. A disabled or unmatched
        configuration returns an empty list, matching the old boolean API's
        truthiness for callers that only care whether anything was queued.
        """
        config = get_webhook_runtime_config(self.config_path)
        routed = route_inbound(payload.get("text") or "", config["webhooks"])
        if routed is None:
            return []
        webhook, text = routed
        if not sender_allowed(
            payload.get("from"), webhook["allowed_senders"]
        ):
            self.log(
                "Inbound SMS not forwarded: sender is not allowed for "
                f"Webhook {webhook['id']}"
            )
            return []
        if not is_valid_target(webhook["url"]):
            return []

        record = {
            "delivery_id": str(uuid.uuid4()),
            "event": payload["event"],
            "webhook_id": webhook["id"],
            "url": webhook["url"],
            "payload": {**payload, "text": text},
            "attempts": 0,
            "next_attempt_at": 0,
        }
        record["payload"]["delivery_id"] = record["delivery_id"]
        with self._lock:
            capacity = self._capacity_for(config["webhook_delivery"])
            while len(self._outbox) >= capacity:
                self._drop_oldest_locked()
            self._outbox[record["delivery_id"]] = record
            self._lanes.setdefault(
                webhook["id"], deque()
            ).append(record["delivery_id"])
            self._persist_outbox()
        return [record["delivery_id"]]

    def pending_count(self) -> int:
        with self._lock:
            return len(self._outbox)

    def pending_for(self, webhook_id: str) -> int:
        with self._lock:
            lane = self._lanes.get(webhook_id)
            return len(lane) if lane else 0

    def pending_by_id(self) -> dict:
        with self._lock:
            return {
                webhook_id: len(lane)
                for webhook_id, lane in self._lanes.items()
                if lane
            }

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)

    ## Worker

    def _reconcile_targets(self):
        """Fail queued deliveries whose Webhook is gone or disabled.

        This must not wait for the record's retry deadline, or a disabled
        target would keep occupying global Outbox capacity for up to an hour
        and a quick re-enable could revive deliveries that should have failed.
        """
        now = time.time()
        if now - self._last_reconcile < 0.2:
            return
        self._last_reconcile = now
        try:
            with open(self.config_path, "r", encoding="utf-8") as cf:
                app_config = json.load(cf)
        except Exception:
            # A missing or unreadable config must not discard pending work;
            # delivery-time checks still handle it.
            return
        if not isinstance(app_config, dict):
            return
        config = normalize_app_webhook_config(app_config)
        live = {
            webhook["id"]: webhook for webhook in config["webhooks"]
        }
        failed = []
        with self._lock:
            for webhook_id in list(self._lanes.keys()):
                webhook = live.get(webhook_id)
                if webhook is not None and webhook["enabled"]:
                    continue
                error = (
                    "webhook removed" if webhook is None
                    else "webhook disabled"
                )
                lane = self._lanes.pop(webhook_id, None) or deque()
                while lane:
                    delivery_id = lane.popleft()
                    record = self._outbox.pop(delivery_id, None)
                    if record is not None:
                        failed.append((record, error))
            if failed:
                self._persist_outbox()
        for record, error in failed:
            self._write_status(record, False, None, error)
            self.log(
                f"Webhook {record.get('event')} "
                f"({record.get('delivery_id')}) to "
                f"{record.get('webhook_id')} dropped: {error}"
            )

    def _next_due_record(self) -> tuple:
        """Return the next due record and the soonest future due time.

        Lanes are rotated so one busy Webhook cannot starve the others.
        """
        now = time.time()
        soonest = None
        with self._lock:
            for webhook_id in list(self._lanes.keys()):
                lane = self._lanes.get(webhook_id)
                if not lane:
                    self._lanes.pop(webhook_id, None)
                    continue
                record = self._outbox.get(lane[0])
                if record is None:
                    lane.popleft()
                    continue
                try:
                    due = float(record.get("next_attempt_at") or 0)
                except (TypeError, ValueError):
                    due = 0
                if due <= now:
                    self._lanes.move_to_end(webhook_id)
                    return record, None
                soonest = due if soonest is None else min(soonest, due)
        return None, soonest

    def _run(self):
        while not self._stop.is_set():
            self._reconcile_targets()
            record, soonest = self._next_due_record()
            if record is None:
                if soonest is None:
                    wait_for = 0.2
                else:
                    wait_for = max(0.0, min(0.2, soonest - time.time()))
                self._stop.wait(wait_for)
                continue
            self._process_record(record)

    def _process_record(self, record: dict):
        delivery_id = record.get("delivery_id")
        ok, status, error, permanent = self._deliver(record)
        config = get_webhook_runtime_config(self.config_path)
        with self._lock:
            current = self._outbox.get(delivery_id)
            if current is None:
                return
            if ok or permanent:
                self._remove_record_locked(delivery_id)
                self._persist_outbox()
            else:
                backoff = self._backoff_for(config["webhook_delivery"])
                attempt = int(current.get("attempts") or 0)
                wait_for = (
                    backoff[min(attempt - 1, len(backoff) - 1)]
                    if backoff else 0
                )
                current["next_attempt_at"] = time.time() + wait_for
                self._persist_outbox()
        if ok or permanent:
            self._write_status(current, ok, status, error)
            if ok:
                self.log(
                    f"Webhook delivered: {current.get('event')} "
                    f"({delivery_id}) to {current.get('webhook_id')}"
                )
            else:
                self.log(
                    f"Webhook failed: {current.get('event')} "
                    f"({delivery_id}) to {current.get('webhook_id')} after "
                    f"{current.get('attempts', 0)} attempt(s): {error}"
                )

    def _deliver(self, record: dict) -> tuple:
        """Attempt delivery once. Returns (ok, status, error, permanent)."""
        config = get_webhook_runtime_config(self.config_path)
        delivery = config["webhook_delivery"]
        webhook_id = record.get("webhook_id")
        webhook = next(
            (
                entry for entry in config["webhooks"]
                if entry["id"] == webhook_id
            ),
            None,
        )
        if webhook is None:
            return False, None, "webhook removed", True
        if not webhook["enabled"]:
            return False, None, "webhook disabled", True
        target = record.get("url")
        if not isinstance(target, str) or not is_valid_target(target):
            return False, None, _INVALID_TARGET_ERROR, True
        max_attempts = self._max_attempts_for(delivery)
        attempt = int(record.get("attempts") or 0) + 1
        if attempt > max_attempts:
            return False, None, "retry limit reached", True
        record["attempts"] = attempt
        with self._lock:
            self._persist_outbox()
        body = encode_payload(record["payload"])
        headers = build_headers(
            record["payload"], body, webhook["secret"], webhook_id
        )
        ok, status, error = post_json(
            target, body, headers, self._timeout_for(delivery)
        )
        if ok:
            return True, status, None, False
        if self._stop.is_set():
            return False, status, "dispatcher stopped", False
        if attempt >= max_attempts:
            return False, status, error, True
        return False, status, error, False

    def _write_status(self, record: dict, ok: bool, status, error):
        payload = {
            "ok": bool(ok),
            "event": record.get("event"),
            "delivery_id": record.get("delivery_id"),
            "http_status": status,
            "attempts": record.get("attempts", 0),
            "error": error,
            "at": iso_now(),
        }
        try:
            write_webhook_status(
                self.status_path,
                record.get("webhook_id") or LEGACY_WEBHOOK_ID,
                payload,
            )
        except Exception as exc:
            self.log(f"Webhook status write failed: {exc}")

    def prune_statuses(self):
        """Drop last-delivery entries for Webhooks no longer configured."""
        config = get_webhook_runtime_config(self.config_path)
        prune_webhook_statuses(
            self.status_path,
            [webhook["id"] for webhook in config["webhooks"]],
        )

## Test delivery (Settings "Send test" runs this in the UI process)

def send_test_webhook(
    config: dict, timeout: float = DEFAULT_TIMEOUT,
    webhook_id: str | None = None,
) -> tuple:
    payload = build_test_payload()
    body = encode_payload(payload)
    headers = build_headers(
        payload, body, config.get("secret", ""), webhook_id
    )
    return post_json(config["url"], body, headers, timeout)
