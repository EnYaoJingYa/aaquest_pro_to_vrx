"""Safety and deterministic-rule tests for the ODM XR APEX ladder recipe."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("odm_xr_apex_recipe", HERE / "build_xr_apex.py")
assert SPEC and SPEC.loader
recipe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recipe)
PROJECT = HERE.parents[2]


class OdmApexRecipeTests(unittest.TestCase):
    def test_reject_project_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT)

    def test_reject_root_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT / "out/odm_apex")

    def test_reject_traversal(self):
        with self.assertRaisesRegex(RuntimeError, "escaped"):
            recipe.verified_output(PROJECT / "out/odm_apex/../../../unsafe")

    def test_accept_fresh_output(self):
        path = PROJECT / "out/odm_apex/unit_test_never_created"
        self.assertEqual(recipe.verified_output(path), path)

    def test_stage_order_ends_at_final_optics(self):
        self.assertEqual(recipe.STAGE_ORDER[0], "v10")
        self.assertEqual(recipe.STAGE_ORDER[-1], "optics")
        self.assertEqual(recipe.STAGE_BODY_SHA["optics"], recipe.FINAL_PAYLOAD_BODY_SHA)
        self.assertEqual(recipe.STAGE_BODY_SHA["frame"][:8], "99c8316c")
        self.assertEqual(recipe.STAGE_BODY_SHA["aperture"][:8], "1f8257bd")

    def test_final_identity_shape(self):
        self.assertEqual(len(recipe.FINAL_APEX_SHA), 64)
        self.assertEqual(len(recipe.FINAL_PAYLOAD_BODY_SHA), 64)
        self.assertEqual(recipe.FINAL_APEX_BYTES, 72380744)
        self.assertEqual(recipe.V10_HASH_SEED.count("-"), 4)

    def test_epoch_token_is_utc(self):
        self.assertEqual(recipe.epoch_token(recipe.STAGE_EPOCH["optics"]), "20261213132851")
        self.assertEqual(recipe.epoch_token(recipe.STAGE_EPOCH["scene"]), "20261116194957")

    def test_superblock_u32_patch_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.bin"
            path.write_bytes(bytes(2048))
            recipe.set_superblock_u32(path, 64, 0x12345678)
            data = path.read_bytes()
            self.assertEqual(data[1088:1092], bytes.fromhex("78563412"))
            self.assertEqual(data[:1088], bytes(1088))

    def test_pin_missing_input_fails(self):
        with self.assertRaisesRegex(RuntimeError, "Missing input"):
            recipe.verify_pins(
                HERE / "missing-odm.img",
                HERE / "missing-persist.img",
                HERE,
                HERE,
                HERE,
                HERE,
            )

    def test_require_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "test failure"):
            recipe.require(False, "test failure")


if __name__ == "__main__":
    unittest.main(verbosity=2)
