import ctypes
import os
import subprocess
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import fleet_features


class StewardScopeTests(unittest.TestCase):
    def test_scope_keeps_the_three_known_values(self):
        for value in ("off", "non-claude-only", "all"):
            with self.subTest(value=value), mock.patch.object(fleet_features, "text", return_value=value):
                self.assertEqual(fleet_features.steward_scope(), value)

    def test_missing_unknown_or_wrongly_typed_value_is_off(self):
        values = (None, "", "on", "ALL", "all ", " all", "Non-Claude-Only", "non-claude", "non-claude_only",
                  1, 0, True, ["all"], {"scope": "all"}, "全厂商")
        for value in values:
            with self.subTest(value=value), mock.patch.object(fleet_features, "text", return_value=value):
                self.assertEqual(fleet_features.steward_scope(), "off")

    def test_unreadable_preference_is_off(self):
        with mock.patch.object(fleet_features, "text", side_effect=OSError("preference domain unavailable")):
            self.assertEqual(fleet_features.steward_scope(), "off")
        with mock.patch.dict(os.environ, {"FLEET_PREFERENCES_SUITE": ""}), mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(fleet_features._domain())
            self.assertIsNone(fleet_features.text("universalSteward"))
            self.assertEqual(fleet_features.steward_scope(), "off")

    @unittest.skipUnless(sys.platform == "darwin", "reads the macOS preference domain")
    def test_real_domain_read_in_an_isolated_suite(self):
        suite = "fleet.tests.steward." + uuid.uuid4().hex
        domain = "org.multi-agent-commander.fleet.preview." + suite
        cf = fleet_features._preferences()
        pointer = ctypes.c_void_p
        cf.CFPreferencesSetAppValue.argtypes = [pointer, pointer, pointer]
        cf.CFPreferencesSetAppValue.restype = None
        cf.CFPreferencesAppSynchronize.argtypes = [pointer]
        cf.CFPreferencesAppSynchronize.restype = ctypes.c_ubyte
        cf.CFNumberCreate.argtypes = [pointer, ctypes.c_int, pointer]
        cf.CFNumberCreate.restype = pointer
        domain_ref = cf.CFStringCreateWithCString(None, domain.encode(), 0x08000100)
        key_ref = cf.CFStringCreateWithCString(None, b"fleet.feature.universalSteward", 0x08000100)
        number = ctypes.c_int32(1)
        wrong_type = cf.CFNumberCreate(None, 3, ctypes.byref(number))
        try:
            with mock.patch.dict(os.environ, {"FLEET_PREFERENCES_SUITE": suite}):
                self.assertEqual(fleet_features._domain(), domain)
                self.assertIsNone(fleet_features.text("universalSteward"))
                self.assertIsNone(fleet_features.choice("codexDesktop"))
                self.assertEqual(fleet_features.steward_scope(), "off")

                cf.CFPreferencesSetAppValue(key_ref, cf.CFStringCreateWithCString(None, b"non-claude-only", 0x08000100), domain_ref)
                self.assertEqual(fleet_features.text("universalSteward"), "non-claude-only")
                self.assertEqual(fleet_features.steward_scope(), "non-claude-only")

                cf.CFPreferencesSetAppValue(key_ref, cf.CFStringCreateWithCString(None, b"all", 0x08000100), domain_ref)
                self.assertEqual(fleet_features.steward_scope(), "all")

                cf.CFPreferencesSetAppValue(key_ref, cf.CFStringCreateWithCString(None, "全厂商".encode(), 0x08000100), domain_ref)
                self.assertEqual(fleet_features.text("universalSteward"), "全厂商")
                self.assertEqual(fleet_features.steward_scope(), "off")

                cf.CFPreferencesSetAppValue(key_ref, wrong_type, domain_ref)
                self.assertIsNone(fleet_features.text("universalSteward"))
                self.assertEqual(fleet_features.steward_scope(), "off")
        finally:
            cf.CFPreferencesSetAppValue(key_ref, None, domain_ref)
            cf.CFPreferencesAppSynchronize(domain_ref)
            cf.CFRelease(wrong_type)
            cf.CFRelease(key_ref)
            cf.CFRelease(domain_ref)
            subprocess.run(["defaults", "delete", domain], check=False, capture_output=True)


if __name__ == "__main__":
    unittest.main()
