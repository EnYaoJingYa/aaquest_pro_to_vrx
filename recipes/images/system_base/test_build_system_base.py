"""Safety and deterministic-rule tests for the SYSTEM base recipe."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import unittest
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("system_base_recipe", HERE / "build_system_base.py")
assert SPEC and SPEC.loader
recipe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recipe)
PROJECT = HERE.parents[2]


class SystemBaseRecipeTests(unittest.TestCase):
    def test_reject_project_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT)

    def test_reject_outside_project(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT.parent / "system-base-output")

    def test_reject_root_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT / "out/system_base")

    def test_reject_traversal(self):
        with self.assertRaisesRegex(RuntimeError, "escaped"):
            recipe.verified_output(PROJECT / "out/system_base/../../../unsafe-system")

    def test_accept_fresh_output(self):
        path = PROJECT / "out/system_base/unit_test_never_created"
        self.assertEqual(recipe.verified_output(path), path)

    def test_matrix_rule_changes_only_graphics_entries(self):
        source = b"""<?xml version='1.0' encoding='UTF-8'?>
<compatibility-matrix version="2.0" type="device">
  <hal format="hidl" optional="false">
    <name>vendor.qti.hardware.display.composer</name>
    <version>3.0</version>
  </hal>
</compatibility-matrix>
"""
        result = recipe.adapt_matrix(source, expected_sha=None)
        root = ElementTree.fromstring(result)
        private = [h for h in root.findall("hal")
                   if h.findtext("name") == recipe.PRIVATE]
        standard = [h for h in root.findall("hal")
                    if h.findtext("name") == recipe.STANDARD]
        self.assertEqual(len(private), 1)
        self.assertEqual(private[0].get("optional"), "true")
        self.assertEqual(len(standard), 1)
        self.assertEqual(standard[0].get("optional"), "false")
        self.assertEqual(standard[0].findtext("version"), "2.3")

    def test_matrix_rejects_unexpected_input(self):
        with self.assertRaisesRegex(RuntimeError, "Expected Quest private"):
            recipe.adapt_matrix(b"<compatibility-matrix/>", expected_sha=None)

    def test_build_prop_rule_adds_apex_and_enables_adb(self):
        source = b"ro.adb.secure=1\npersist.sys.usb.config=none\n"
        result = recipe.adapt_system_build_prop(source, expected_sha=None)
        self.assertEqual(
            result,
            b"ro.adb.secure=1\npersist.sys.usb.config=adb\nro.apex.updatable=true\n",
        )

    def test_build_prop_rejects_existing_apex_mode(self):
        with self.assertRaisesRegex(RuntimeError, "Existing APEX"):
            recipe.adapt_system_build_prop(b"ro.apex.updatable=false\n", expected_sha=None)

    def test_adb_key_is_pinned(self):
        key = recipe.authorized_adb_key()
        self.assertEqual(len(key), 714)
        self.assertEqual(hashlib.sha256(key).hexdigest(), recipe.ADB_KEY_SHA)

    def test_commands_have_fixed_bookkeeping_bounds(self):
        attrs = (0, 0, 0o100644, {"security.selinux": b"u:object_r:system_file:s0\0"})
        prop_attrs = (0, 0, 0o100600, {"security.selinux": b"u:object_r:system_file:s0\0"})
        commands = recipe.debugfs_commands(attrs, prop_attrs, attrs)
        self.assertEqual(commands[0], "set_current_time 20261116140954")
        self.assertEqual(commands[-1], "set_current_time 20261116140955")
        self.assertIn("write vndk_v30.apex com.android.vndk.v30.apex", commands)
        self.assertIn("write usb_adbkey.pub adb_keys", commands)
        self.assertNotIn("rm /adb_keys", commands)

    def test_parse_arguments_requires_all_pins(self):
        args = recipe.parse_arguments([
            "--quest-system", "q_system.img",
            "--quest-vendor", "q_vendor.img",
            "--vrx-system-ext", "v_ext.img",
            "--vndk-apex", "vndk.apex",
            "--toolchain", "tools",
            "--ext4-module", "ext4",
            "--output", "out/system_base/test",
        ])
        self.assertEqual(args.vndk_apex, Path("vndk.apex"))

    def test_pin_missing_source_fails(self):
        with self.assertRaisesRegex(RuntimeError, "Missing input"):
            recipe.verify_pins(
                HERE / "missing-system.img",
                HERE / "missing-vendor.img",
                HERE / "missing-system-ext.img",
                HERE / "missing-vndk.apex",
                HERE,
                HERE,
            )

    def test_require_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "test failure"):
            recipe.require(False, "test failure")


if __name__ == "__main__":
    unittest.main(verbosity=2)
