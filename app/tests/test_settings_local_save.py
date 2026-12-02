"""Shared-seam tests for a local (on-device) Settings save.

The Kivy screen has no automated seam, so the merge that keeps a remote change
alive is exercised through `settingsSvc.save_local_settings`: the caller passes
only the fields the form owns, exactly as the screen does, and the module fills
the rest from a fresh read.
"""

import glob
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from services import settingsSvc, webhookSvc


class LocalSaveTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config_path = os.path.join(self.tmp.name, "config.json")
        self.write_config(self.stored_config())

    def tearDown(self):
        self.tmp.cleanup()

    def stored_config(self) -> dict:
        return {
            "app": "opensms",
            "port": 9292,
            "boot": False,
            "permissions": True,
            "revision": 3,
            "unknown_top_level": "internal",
            "webhook_delivery": {
                "timeout": 7,
                "max_attempts": 4,
                "backoff": [1, 2, 3],
                "capacity": 250,
                "unknown_delivery": "internal",
            },
            "webhooks": [
                {
                    "id": "wh_11111111",
                    "name": "Remote",
                    "enabled": True,
                    "url": "https://remote.example.lan/hooks/opensms",
                    "secret": "remote-secret",
                    "keyword": "#remote",
                    "strip_prefix": "keyword_and_separator",
                    "allowed_senders": ["+14155552671"],
                    "unknown_webhook": "internal",
                },
            ],
        }

    def write_config(self, config: dict):
        with open(self.config_path, "w", encoding="utf-8") as config_file:
            json.dump(config, config_file)

    def read_config(self) -> dict:
        with open(self.config_path, encoding="utf-8") as config_file:
            return json.load(config_file)

    def writable_webhooks(self, current: dict) -> list:
        return [
            {
                key: value
                for key, value in entry.items()
                if key != "secret_set"
            }
            for entry in settingsSvc.writable_settings(current)["webhooks"]
        ]

    def write_remote_settings(self, **overrides) -> dict:
        current = settingsSvc.load_settings(self.config_path)
        remote_settings = settingsSvc.writable_settings(current)
        remote_settings["revision"] = current["revision"]
        delivery_overrides = overrides.pop("delivery", None)
        if delivery_overrides:
            remote_settings["webhook_delivery"].update(delivery_overrides)
        webhook_overrides = overrides.pop("webhook", None)
        remote_settings["webhooks"] = self.writable_webhooks(current)
        if webhook_overrides:
            remote_settings["webhooks"][0].update(webhook_overrides)
        remote_settings.update(overrides)
        return settingsSvc.save_settings(self.config_path, remote_settings)

    def tmp_files(self) -> list:
        return glob.glob(os.path.join(self.tmp.name, "*.tmp"))

    def screen_form(self, current: dict, **overrides) -> dict:
        """Mimic the screen showing freshly read Settings, then editing them.

        Only the fields the screen owns are carried; the secret is omitted
        unless the operator typed a new one.
        """
        writable = settingsSvc.writable_settings(current)
        form = {
            "port": writable["port"],
            "boot": writable["boot"],
            "revision": current["revision"],
            "webhooks": self.writable_webhooks(current),
        }
        form.update(overrides)
        return form

    def webhook_form(self, **overrides) -> dict:
        current = settingsSvc.load_settings(self.config_path)
        entry = self.writable_webhooks(current)[0]
        entry.update(overrides)
        return {"webhooks": [entry]}


class WritableSettingsTests(LocalSaveTestCase):

    def test_settings_use_the_dispatcher_delivery_defaults(self):
        self.assertEqual(
            settingsSvc.default_webhook_settings(),
            webhookSvc.default_webhook_delivery(),
        )

    def test_default_backoff_lists_are_not_shared(self):
        settings = settingsSvc.default_settings()
        settings["webhook_delivery"]["backoff"].append(1)

        self.assertEqual(
            settingsSvc.default_settings()["webhook_delivery"]["backoff"],
            [5, 30],
        )
        self.assertEqual(
            webhookSvc.default_webhook_delivery()["backoff"], [5, 30]
        )

    def test_invalid_stored_retry_values_report_the_effective_defaults(self):
        config = self.stored_config()
        config["webhook_delivery"].update({
            "timeout": 0,
            "max_attempts": "many",
            "backoff": [],
            "capacity": 99999,
        })
        self.write_config(config)

        writable = settingsSvc.writable_settings(
            settingsSvc.load_settings(self.config_path)
        )

        delivery = writable["webhook_delivery"]
        self.assertEqual(delivery["timeout"], webhookSvc.DEFAULT_TIMEOUT)
        self.assertEqual(
            delivery["max_attempts"], webhookSvc.DEFAULT_MAX_ATTEMPTS
        )
        self.assertEqual(
            delivery["backoff"], list(webhookSvc.DEFAULT_BACKOFF)
        )
        self.assertEqual(delivery["capacity"], webhookSvc.DEFAULT_CAPACITY)


class LocalSaveMergeTests(LocalSaveTestCase):
    def test_entering_then_saving_keeps_a_remote_webhook_target(self):
        # The screen re-reads on entry, so it shows the remote target.
        current = settingsSvc.load_settings(self.config_path)
        form = self.screen_form(current, port=9393)

        saved = settingsSvc.save_local_settings(self.config_path, form)

        self.assertEqual(saved["revision"], 4)
        self.assertEqual(saved["port"], 9393)
        webhook = saved["webhooks"][0]
        self.assertEqual(
            webhook["url"], "https://remote.example.lan/hooks/opensms"
        )
        self.assertEqual(webhook["secret"], "remote-secret")
        on_disk = self.read_config()
        self.assertEqual(on_disk["revision"], 4)
        self.assertEqual(on_disk["webhooks"][0]["url"], webhook["url"])
        self.assertEqual(on_disk["webhooks"][0]["secret"], "remote-secret")

    def test_fields_the_form_does_not_own_keep_their_freshly_read_values(self):
        # A port-only local save must not touch the Webhooks at all.
        form = {"port": 9393}

        saved = settingsSvc.save_local_settings(self.config_path, form)

        webhook = saved["webhooks"][0]
        self.assertEqual(
            webhook["url"], "https://remote.example.lan/hooks/opensms"
        )
        self.assertEqual(webhook["secret"], "remote-secret")
        self.assertEqual(saved["webhook_delivery"]["timeout"], 7)
        self.assertEqual(saved["webhook_delivery"]["max_attempts"], 4)
        self.assertEqual(saved["webhook_delivery"]["backoff"], [1, 2, 3])
        self.assertEqual(saved["webhook_delivery"]["capacity"], 250)
        self.assertEqual(saved["unknown_top_level"], "internal")
        self.assertEqual(webhook["unknown_webhook"], "internal")
        self.assertEqual(saved["permissions"], True)
        self.assertEqual(self.read_config(), saved)

    def test_an_untouched_secret_keeps_the_stored_value(self):
        form = self.webhook_form(
            url="https://new.example.lan/hooks/opensms"
        )

        saved = settingsSvc.save_local_settings(self.config_path, form)

        self.assertEqual(
            saved["webhooks"][0]["url"],
            "https://new.example.lan/hooks/opensms",
        )
        self.assertEqual(saved["webhooks"][0]["secret"], "remote-secret")

    def test_an_edited_secret_replaces_the_stored_value(self):
        form = self.webhook_form(secret="local-secret")

        saved = settingsSvc.save_local_settings(self.config_path, form)

        self.assertEqual(saved["webhooks"][0]["secret"], "local-secret")
        self.assertEqual(
            self.read_config()["webhooks"][0]["secret"], "local-secret"
        )

    def test_clearing_the_secret_field_clears_the_stored_secret(self):
        form = self.webhook_form(secret="")

        saved = settingsSvc.save_local_settings(self.config_path, form)

        self.assertEqual(saved["webhooks"][0]["secret"], "")
        self.assertEqual(self.read_config()["webhooks"][0]["secret"], "")

    def test_a_legacy_config_gains_defaults_and_keeps_a_saved_port(self):
        self.write_config({
            "app": "opensms",
            "port": 9292,
            "boot": False,
            "webhook": {
                "enabled": False,
                "url": "",
                "secret": "",
            },
        })

        saved = settingsSvc.save_local_settings(
            self.config_path, {"port": 9393}
        )

        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["port"], 9393)
        self.assertEqual(saved["webhooks"][0]["id"], "wh_legacy")
        self.assertEqual(saved["webhook_delivery"]["timeout"], 10)
        self.assertEqual(saved["webhook_delivery"]["max_attempts"], 3)
        self.assertEqual(
            saved["webhook_delivery"]["backoff"], [5, 30]
        )
        self.assertEqual(saved["webhook_delivery"]["capacity"], 100)

    def test_a_local_save_adds_and_removes_webhooks(self):
        current = settingsSvc.load_settings(self.config_path)
        form = self.screen_form(current)
        form["webhooks"] = [
            {
                "name": "Second",
                "enabled": True,
                "url": "https://second.example.lan/hook",
                "keyword": "#second",
                "strip_prefix": "keyword",
                "allowed_senders": [],
            }
        ]

        saved = settingsSvc.save_local_settings(self.config_path, form)

        self.assertEqual(len(saved["webhooks"]), 1)
        self.assertEqual(saved["webhooks"][0]["name"], "Second")
        self.assertNotEqual(saved["webhooks"][0]["id"], "wh_11111111")
        self.assertEqual(saved["webhooks"][0]["secret"], "")


class StaleSettingsFormRegressionTests(LocalSaveTestCase):

    def test_a_stale_full_save_is_rejected(self):
        current = settingsSvc.load_settings(self.config_path)
        stale_form = self.screen_form(current, port=9393)
        self.write_remote_settings(
            webhook={
                "url": "https://remote-after-open.example.lan/hooks/opensms",
            },
            delivery={
                "timeout": 11,
                "max_attempts": 6,
                "backoff": [2, 4, 8],
                "capacity": 300,
            },
        )
        before = self.read_config()

        with self.assertRaises(settingsSvc.SettingsRevisionConflict):
            settingsSvc.save_local_settings(self.config_path, stale_form)

        self.assertEqual(self.read_config(), before)
        self.assertEqual(before["revision"], 4)
        self.assertEqual(
            before["webhooks"][0]["url"],
            "https://remote-after-open.example.lan/hooks/opensms",
        )
        self.assertEqual(before["webhook_delivery"]["timeout"], 11)
        self.assertEqual(self.tmp_files(), [])

    def test_a_save_without_a_revision_still_keeps_remote_webhook_changes(self):
        # The auto-start switch and permission flow deliberately write only
        # their own field, without a Revision, and must not replace cards.
        self.write_remote_settings(
            webhook={
                "url": "https://remote-after-open.example.lan/hooks/opensms",
            },
            delivery={"timeout": 11},
        )

        saved = settingsSvc.save_local_settings(
            self.config_path, {"boot": True}
        )

        self.assertTrue(saved["boot"])
        self.assertEqual(
            saved["webhooks"][0]["url"],
            "https://remote-after-open.example.lan/hooks/opensms",
        )
        self.assertEqual(saved["webhook_delivery"]["timeout"], 11)
        self.assertEqual(saved["webhooks"][0]["secret"], "remote-secret")

    def test_an_invalid_stale_form_rejects_the_whole_save(self):
        stale_form = {"port": settingsSvc.PORT_MIN - 1}
        self.write_remote_settings(
            webhook={
                "url": "https://remote-after-open.example.lan/hooks/opensms",
            },
            delivery={"timeout": 11},
        )
        before = self.read_config()

        with self.assertRaises(settingsSvc.SettingsValidationError):
            settingsSvc.save_local_settings(self.config_path, stale_form)

        self.assertEqual(self.read_config(), before)
        self.assertEqual(before["revision"], 4)
        self.assertEqual(
            before["webhooks"][0]["url"],
            "https://remote-after-open.example.lan/hooks/opensms",
        )
        self.assertEqual(before["webhook_delivery"]["timeout"], 11)
        self.assertEqual(before["unknown_top_level"], "internal")
        self.assertEqual(before["webhooks"][0]["unknown_webhook"], "internal")
        self.assertEqual(self.tmp_files(), [])


class PermissionConfirmationSaveTests(LocalSaveTestCase):
    def test_permission_confirmation_preserves_a_remote_write_after_a_stale_read(self):
        stored_settings = self.stored_config()
        stored_settings["permissions"] = False
        self.write_config(stored_settings)
        stale = settingsSvc.load_settings(self.config_path)
        self.assertEqual(stale["revision"], 3)
        self.write_remote_settings(
            webhook={
                "url": "https://remote-after-open.example.lan/hooks/opensms",
                "secret": "remote-after-open-secret",
            },
            delivery={
                "timeout": 11,
                "max_attempts": 6,
                "backoff": [2, 4, 8],
                "capacity": 300,
            },
        )

        saved = settingsSvc.save_local_settings(
            self.config_path, {"permissions": True}
        )

        self.assertEqual(saved["revision"], 5)
        self.assertEqual(saved["permissions"], True)
        webhook = saved["webhooks"][0]
        self.assertEqual(
            webhook["url"], "https://remote-after-open.example.lan/hooks/opensms"
        )
        self.assertEqual(webhook["secret"], "remote-after-open-secret")
        self.assertEqual(saved["webhook_delivery"]["timeout"], 11)
        self.assertEqual(saved["webhook_delivery"]["max_attempts"], 6)
        self.assertEqual(saved["webhook_delivery"]["backoff"], [2, 4, 8])
        self.assertEqual(saved["webhook_delivery"]["capacity"], 300)
        self.assertEqual(saved["unknown_top_level"], "internal")
        self.assertEqual(webhook["unknown_webhook"], "internal")
        self.assertEqual(self.read_config(), saved)
        self.assertEqual(self.tmp_files(), [])


class LocalSaveValidationTests(LocalSaveTestCase):

    def assert_rejected(self, form: dict, error_class):
        before = self.read_config()

        with self.assertRaises(error_class):
            settingsSvc.save_local_settings(self.config_path, form)

        self.assertEqual(self.read_config(), before)
        self.assertEqual(self.tmp_files(), [])

    def test_a_non_boolean_permission_rejects_the_whole_save(self):
        self.assert_rejected(
            {"permissions": "true"}, settingsSvc.SettingsValidationError
        )

    def test_an_out_of_range_port_rejects_the_whole_save(self):
        for port in (
            settingsSvc.PORT_MIN - 1,
            settingsSvc.PORT_MAX + 1,
        ):
            with self.subTest(port=port):
                self.assert_rejected(
                    {"port": port}, settingsSvc.SettingsValidationError
                )

    def test_a_non_integer_port_rejects_the_whole_save(self):
        self.assert_rejected(
            {"port": "9393"}, settingsSvc.SettingsValidationError
        )

    def test_a_boolean_port_rejects_the_whole_save(self):
        self.assert_rejected({"port": True}, settingsSvc.SettingsValidationError)

    def test_enabling_forwarding_without_a_valid_target_rejects_the_save(self):
        for url in ("", "not-a-url", "ftp://proxy.example.lan/hooks", "http:///x"):
            with self.subTest(url=url):
                self.assert_rejected(
                    self.webhook_form(enabled=True, url=url),
                    settingsSvc.SettingsRuleError,
                )

    def test_a_credentialed_target_rejects_the_whole_local_save(self):
        credentialed_url = (
            "http://local-user:local-password@remote.example.lan/hooks/opensms"
        )
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.assert_rejected(
                    self.webhook_form(
                        enabled=enabled, url=credentialed_url
                    ),
                    settingsSvc.SettingsRuleError,
                )

    def test_an_unrelated_save_cannot_preserve_a_legacy_credentialed_target(self):
        config = self.stored_config()
        config["webhooks"][0]["url"] = (
            "http://legacy-user:legacy-password@remote.example.lan/"
            "hooks/opensms"
        )
        self.write_config(config)

        self.assert_rejected(
            {"port": 9393}, settingsSvc.SettingsRuleError
        )

    def test_both_port_bounds_are_accepted(self):
        for port in (settingsSvc.PORT_MIN, settingsSvc.PORT_MAX):
            with self.subTest(port=port):
                saved = settingsSvc.save_local_settings(
                    self.config_path, {"port": port}
                )
                self.assertEqual(saved["port"], port)


if __name__ == "__main__":
    unittest.main()
