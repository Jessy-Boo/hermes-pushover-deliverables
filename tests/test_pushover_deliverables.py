"""Unit tests for hermes-pushover-deliverables (stdlib unittest, no pytest).

Run with the Hermes venv:  venv/bin/python -m unittest discover -s tests -v

The adapter imports gateway.* (Hermes core), so these tests run inside the
Hermes environment. Credentials are always patched — no test reads or needs
real secrets.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import unittest
from unittest import mock

PLUGIN_DIR = pathlib.Path(__file__).resolve().parents[1]


def _load_package(name: str):
    """Import the plugin directory as a package despite the dashed repo name."""
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pkg = _load_package("hpd_test_pkg")
adapter = importlib.import_module("hpd_test_pkg.adapter")
tools = importlib.import_module("hpd_test_pkg.tools")

PNG_MAGIC = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

BLANK_SETTINGS = {
    "send_timeout_seconds": 30,
    "critical_retry_seconds": 60,
    "critical_expire_seconds": 3600,
    "default_device": "",
    "sound_quiet": "",
    "sound_normal": "",
    "sound_high": "",
    "sound_critical": "",
}


class CredsTests(unittest.TestCase):
    """Rule 11: credentials come from the scoped secret route only."""

    def test_creds_ignore_process_environment(self):
        """A bare os.environ read under multiplexing could leak another
        profile's key — the adapter must not make one. Environment values
        present, scoped route empty, result must be empty."""
        with mock.patch.dict(os.environ, {"PUSHOVER_USER_KEY": "u" * 30, "PUSHOVER_APP_TOKEN": "t" * 30}), \
                mock.patch.object(adapter, "get_scoped_secret", lambda name, default="": ""):
            self.assertEqual(adapter._creds(), ("", ""))
            self.assertFalse(adapter._creds_configured())

    def test_creds_prefer_scoped_secret(self):
        values = {"PUSHOVER_USER_KEY": "ukey123", "PUSHOVER_APP_TOKEN": "tok123"}
        with mock.patch.object(adapter, "get_scoped_secret", lambda name, default="": values.get(name, "")):
            self.assertEqual(adapter._creds(), ("ukey123", "tok123"))
            self.assertTrue(adapter._creds_configured())


class SeverityFieldTests(unittest.TestCase):
    def test_severity_priority_is_pinned(self):
        for severity, priority in (("quiet", "-1"), ("normal", "0"), ("high", "1"), ("critical", "2")):
            with self.subTest(severity=severity):
                self.assertEqual(adapter._severity_fields(severity, "hello")["priority"], priority)

    def test_quiet_is_silent_and_normal_omits_sound(self):
        self.assertEqual(adapter._severity_fields("quiet", "m")["sound"], "none")
        self.assertNotIn("sound", adapter._severity_fields("normal", "m"))

    def test_critical_carries_retry_and_expire(self):
        fields = adapter._severity_fields("critical", "page")
        self.assertEqual(fields["retry"], "60")
        self.assertEqual(fields["expire"], "3600")

    def test_critical_retry_clamped_to_pushover_range(self):
        clamped = dict(BLANK_SETTINGS, critical_retry_seconds=1, critical_expire_seconds=999999)
        with mock.patch.object(adapter, "load_settings", lambda: clamped):
            fields = adapter._severity_fields("critical", "page")
        self.assertEqual(fields["retry"], "30")
        self.assertEqual(fields["expire"], "10800")

    def test_message_and_title_truncated(self):
        fields = adapter._severity_fields("normal", "x" * 5000, title="t" * 400)
        self.assertEqual(len(fields["message"]), adapter.MAX_MESSAGE_LENGTH)
        self.assertEqual(len(fields["title"]), adapter.MAX_TITLE_LENGTH)

    def test_yaml_extra_overrides_settings_and_defaults(self):
        settings = dict(BLANK_SETTINGS, sound_critical="siren", default_device="settings-device")
        with mock.patch.object(adapter, "load_settings", lambda: settings):
            fields = adapter._severity_fields(
                "critical", "page", extra={"sound": "bike", "device": "yaml-device"}
            )
        self.assertEqual(fields["sound"], "bike")  # YAML extra wins over settings and default
        self.assertEqual(fields["device"], "yaml-device")

    def test_resolve_severity(self):
        self.assertEqual(adapter._resolve_severity("normal", "critical"), "critical")
        self.assertEqual(adapter._resolve_severity("normal", "not-a-severity"), "normal")
        self.assertEqual(adapter._resolve_severity("high", ""), "high")


class AttachmentValidationTests(unittest.TestCase):
    def test_validate_attachment_accepts_png(self):
        target = pathlib.Path(self.enterContext(_tempdir())) / "art.png"
        target.write_bytes(PNG_MAGIC)
        path, mime = tools.validate_attachment(str(target))
        self.assertEqual(path, target)
        self.assertEqual(mime, "image/png")

    def test_validate_attachment_sniffs_content_not_extension(self):
        liar = pathlib.Path(self.enterContext(_tempdir())) / "not-really.png"
        liar.write_bytes(b"just text with a png extension")
        with self.assertRaisesRegex(ValueError, "images only"):
            tools.validate_attachment(str(liar))

    def test_validate_attachment_rejects_oversize(self):
        big = pathlib.Path(self.enterContext(_tempdir())) / "big.png"
        big.write_bytes(PNG_MAGIC + b"\x00" * (tools.MAX_ATTACHMENT_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "5.0 MB"):
            tools.validate_attachment(str(big))

    def test_validate_attachment_missing_file(self):
        missing = pathlib.Path(self.enterContext(_tempdir())) / "nope.png"
        with self.assertRaisesRegex(ValueError, "not found"):
            tools.validate_attachment(str(missing))


class SendFileHandlerTests(unittest.TestCase):
    def test_send_file_requires_message(self):
        target = pathlib.Path(self.enterContext(_tempdir())) / "art.png"
        target.write_bytes(PNG_MAGIC)
        result = json.loads(tools.send_file({"file_path": str(target), "message": "  "}))
        self.assertFalse(result["ok"])
        self.assertIn("message is required", result["error"])

    def test_send_file_rejects_bad_priority(self):
        target = pathlib.Path(self.enterContext(_tempdir())) / "art.png"
        target.write_bytes(PNG_MAGIC)
        result = json.loads(tools.send_file({"file_path": str(target), "message": "m", "priority": 7}))
        self.assertFalse(result["ok"])
        self.assertIn("priority", result["error"])

    def test_send_file_fails_closed_without_credentials(self):
        target = pathlib.Path(self.enterContext(_tempdir())) / "art.png"
        target.write_bytes(PNG_MAGIC)
        with mock.patch.object(tools, "get_secret", lambda name, default="": ""):
            result = json.loads(tools.send_file({"file_path": str(target), "message": "m"}))
        self.assertFalse(result["ok"])
        self.assertIn("not configured", result["error"])


def _tempdir():
    import tempfile

    return tempfile.TemporaryDirectory()


if __name__ == "__main__":
    unittest.main()
