"""Safety and deterministic-rule tests for the complete ODM_B recipe."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from subprocess import CompletedProcess
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("odm_b_recipe", HERE / "build_odm_b.py")
assert SPEC and SPEC.loader
recipe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recipe)
PROJECT = HERE.parents[2]


class OdmBRecipeTests(unittest.TestCase):
    def test_failed_component_reports_its_log(self):
        command = ["python", "-I", "-B", "build_qvr_pose_probe.py"]
        log = Mock(spec=Path)
        log.name = "component-qvr-pose.log"
        failure = CompletedProcess(command, 2, b"built_not_byte_exact", b"")
        with patch.object(recipe.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, r"component-qvr-pose\.log"):
                recipe.run_component(command, log, PROJECT)
        log.write_bytes.assert_called_once_with(failure.stdout)

    def test_reject_project_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT)

    def test_reject_odm_root_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT / "out/odm_b")

    def test_reject_traversal(self):
        with self.assertRaisesRegex(RuntimeError, "escaped"):
            recipe.verified_output(PROJECT / "out/odm_b/../../../unsafe")

    def test_accept_fresh_output(self):
        path = PROJECT / "out/odm_b/unit_test_never_created"
        self.assertEqual(recipe.verified_output(path), path)

    def test_target_identity_shape(self):
        self.assertEqual(len(recipe.TARGET_SHA), 64)
        self.assertEqual(recipe.IMAGE_BYTES, 83_886_080)
        self.assertEqual(recipe.TARGET_SHA[:8], "eeebc0c8")
        self.assertEqual(recipe.COMPONENT_SHA["apex"][0], "afb5d246c900e68ac9ff12e24f78b0b0e982d31921c251d24f9b408e9e053fb9")

    def test_layout_apex_stage_set(self):
        self.assertEqual(set(recipe.LAYOUT_APEX), {"v10", "perf", "scene", "mesh", "frame"})
        self.assertEqual(recipe.LAYOUT_APEX["v10"][0], 68_186_440)
        self.assertEqual(recipe.LAYOUT_APEX["perf"][1], 1_355)
        self.assertEqual(recipe.LAYOUT_APEX["scene"][1], 578)
        self.assertEqual(recipe.LAYOUT_APEX["mesh"][1], 386)
        self.assertEqual(recipe.LAYOUT_APEX["frame"][1], 385)

    def test_policy_ladder_matches_reviewed_identities(self):
        policies = recipe.build_policy(None)
        self.assertEqual(recipe.sha_bytes(policies["clocks"]), recipe.POLICY_SHA["clocks"])
        self.assertEqual(recipe.sha_bytes(policies["platform"]), recipe.POLICY_SHA["platform"])
        self.assertEqual(recipe.sha_bytes(policies["v297"]), recipe.POLICY_SHA["v297"])
        self.assertEqual(len(policies["v297"]), 11_887)

    def test_carrier_sparse_layout(self):
        data = recipe.carrier(450_400, (70,))
        self.assertEqual(len(data), 450_400)
        self.assertEqual(data[70 * 4096:(71 * 4096)], b"\0" * 4096)
        self.assertNotEqual(data[:4096], b"\0" * 4096)
        self.assertNotEqual(data[71 * 4096:72 * 4096], b"\0" * 4096)
        with self.assertRaisesRegex(ValueError, "out of range"):
            recipe.carrier(8192, (2,))

    def test_zero_mask_identity(self):
        data = b"A" * 4096 + b"\0" * 4096 + b"B" * 100
        zeroes, mask = recipe.zero_mask_identity(data)
        self.assertEqual(zeroes, 1)
        self.assertEqual(mask, recipe.sha_bytes(bytes([0, 1, 0])))

    def test_set_properties_preserves_order_and_replaces(self):
        source = b"a=1\nb=2\n# c\n"
        result = recipe.set_properties(source, {"b": "3", "x": "4"}, "layout")
        self.assertEqual(result, b"a=1\nb=3\n# c\n\n# layout\nx=4\n")

    def test_metadata_attrs(self):
        meta = recipe.attrs(0o100755, "vrx_clocks_hal_exec")
        self.assertEqual(meta[2], 0o100755)
        self.assertEqual(meta[3]["security.selinux"], b"u:object_r:vrx_clocks_hal_exec:s0\0")

    def test_reference_is_optional(self):
        args = recipe.parse_args([
            "--source", "source.img", "--quest-odm", "quest-odm.img",
            "--quest-vendor", "quest-vendor.img", "--quest-system", "quest-system.img",
            "--vrx-dtbo-a", "dtbo_a.img", "--vrx-dtbo-b", "dtbo_b.img",
            "--vrx-persist", "persist.img", "--vndk-apex", "vndk.apex",
            "--headers", "headers.tgz", "--runtime-keys", "keys",
            "--toolchain", "ext4", "--ext4-module", "ext4py",
            "--sdk-root", "sdk", "--output", "out/odm_b/test",
        ])
        self.assertIsNone(args.reference)

    def test_require_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "test failure"):
            recipe.require(False, "test failure")


if __name__ == "__main__":
    unittest.main(verbosity=2)
