"""Safety and rule tests for the VENDOR_B recipe; no image or device is opened."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("vendor_b_recipe", HERE / "build_vendor_b.py")
assert SPEC and SPEC.loader
recipe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recipe)
PROJECT = HERE.parents[2]


class VendorRecipeTests(unittest.TestCase):
    """Exercise fail-closed output checks and deterministic stage rules."""

    def test_reject_project_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT)

    def test_reject_outside_project(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT.parent / "vendor-output")

    def test_reject_vendor_root_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT / "out/vendor_b")

    def test_reject_traversal(self):
        with self.assertRaisesRegex(RuntimeError, "escaped"):
            recipe.verified_output(PROJECT / "out/vendor_b/../../../unsafe-vendor")

    def test_accept_fresh_scoped_output(self):
        path = PROJECT / "out/vendor_b/unit_test_never_created"
        self.assertEqual(recipe.verified_output(path), path)

    def test_append_contexts_preserves_parent_and_exact_suffix(self):
        parent = b"one two\nthree four\n\n"
        result = recipe.append_context_rules(parent, (b"alpha beta", b"gamma delta"))
        self.assertEqual(result, b"one two\nthree four\n\nalpha beta\ngamma delta\n")

    def test_append_contexts_enforces_expected_hash(self):
        parent = b"one\n"
        expected = hashlib.sha256(b"one\n\nalpha\n").hexdigest()
        self.assertEqual(
            recipe.append_context_rules(parent, (b"alpha",), expected),
            b"one\n\nalpha\n",
        )
        with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
            recipe.append_context_rules(parent, (b"other",), expected)

    def test_poweropt_rule_is_narrow(self):
        service = (
            b"prefix\n"
            b"service poweropt-service /vendor/bin/poweropt-service\n"
            b"    class main\n"
            b"    user root\n"
            b"    group system\n"
            b"suffix\n"
        )
        result = recipe.poweropt_replacement(service, expected_sha=None)
        self.assertIn(b"\n    disabled\nsuffix\n", result)
        self.assertEqual(result.count(b"disabled"), 1)
        with self.assertRaisesRegex(RuntimeError, "already disabled"):
            recipe.poweropt_replacement(result, expected_sha=None)

    def test_poweropt_rejects_changed_service(self):
        with self.assertRaisesRegex(RuntimeError, "Unexpected stock"):
            recipe.poweropt_replacement(b"service poweropt-service /wrong\n")

    def test_every_stage_starts_with_its_fixed_time(self):
        self.assertEqual(
            recipe.stage_commands("cvp-nordic")[0],
            "set_current_time 20261117211517",
        )
        self.assertEqual(
            recipe.stage_commands("displayconfig-labels")[0],
            "set_current_time 20261118024635",
        )
        self.assertEqual(
            recipe.stage_commands("displayconfig-closure")[0],
            "set_current_time 20261118025501",
        )
        self.assertEqual(
            recipe.stage_commands("poweropt-disabled")[0],
            "set_current_time 20261119171525",
        )

    def test_stage_order_matches_reviewed_ext4_behavior(self):
        commands = recipe.stage_commands("poweropt-disabled")
        self.assertEqual(commands[1], f"rm {recipe.POWEROPT_RC}")
        self.assertEqual(commands[2:5], [
            "cd /etc/init",
            "write source_0 poweropt-service.rc",
            f"set_inode_field {recipe.POWEROPT_RC} uid 0",
        ])
        self.assertEqual(
            commands[-1],
            f"ea_set -f source_0.security.selinux {recipe.POWEROPT_RC} security.selinux",
        )

    def test_expected_changes_include_only_reviewed_paths(self):
        self.assertEqual(len(recipe.EXPECTED_CHANGES), 11)
        self.assertEqual(recipe.EXPECTED_CHANGES[recipe.CONTEXTS], ["sha256", "size"])
        self.assertEqual(recipe.EXPECTED_CHANGES[recipe.POWEROPT_RC], ["sha256", "size"])
        self.assertEqual(recipe.EXPECTED_CHANGES[recipe.NORDIC_SERVICE], ["xattrs"])

    def test_reference_is_optional(self):
        args = recipe.parse_arguments([
            "--source", "vendor.img",
            "--donor", "quest_vendor.img",
            "--toolchain", "tools",
            "--ext4-module", "reader",
            "--output", "out/vendor_b/test",
        ])
        self.assertIsNone(args.reference)

    def test_reference_is_explicit_only(self):
        args = recipe.parse_arguments([
            "--source", "vendor.img",
            "--donor", "quest_vendor.img",
            "--toolchain", "tools",
            "--ext4-module", "reader",
            "--output", "out/vendor_b/test",
            "--reference", "comparison.img",
        ])
        self.assertEqual(args.reference, Path("comparison.img"))

    def test_pin_missing_source_fails(self):
        with self.assertRaisesRegex(RuntimeError, "Missing input"):
            recipe.verify_pins(
                HERE / "missing-source.img",
                HERE / "missing-donor.img",
                None,
                HERE,
                HERE,
            )

    def test_require_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "test failure"):
            recipe.require(False, "test failure")


if __name__ == "__main__":
    unittest.main(verbosity=2)
