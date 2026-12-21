"""Safety and comparison unit tests; no image or device is opened or written."""
from pathlib import Path
import importlib.util
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("product_recipe", HERE / "build_product_b.py")
assert SPEC and SPEC.loader
recipe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recipe)
PROJECT = HERE.parents[2]


class ProductRecipeTests(unittest.TestCase):
    """Exercise fail-closed output checks and exact semantic differences."""

    def test_display_properties(self):
        donor = b"ro.ovr.timewarpViewportWidth=3600\npersist.sys.usb.config=none\n"
        self.assertEqual(recipe.vrx_properties(donor),
                         b"ro.ovr.timewarpViewportWidth=4560\nro.ovr.sliceCountY=1\n"
                         b"persist.sys.usb.config=adb\n")
        for extra in (
                      b"ro.ovr.sliceCountY=2\n", b" debug.oculus.sliceCountY=3\n",
                      b"ro.ovr.timewarpViewportWidth=3600\n"):
            with self.assertRaises(RuntimeError):
                recipe.vrx_properties(donor + extra)

    def test_preserve_quest_boundary_preferences(self):
        donor = b"ro.ovr.timewarpViewportWidth=3600\npersist.sys.usb.config=none\n"
        for suffix in (b"", b"_v2"):
            key = b"persist.oculus.auto_stationary_in_vr_home" + suffix
            self.assertNotIn(key, recipe.vrx_properties(donor))
            for value in (b"0", b"1"):
                line = key + b"=" + value + b"\n"
                self.assertEqual(recipe.vrx_properties(donor + line), recipe.vrx_properties(donor) + line)

    def test_quest_pro_vertical_slice_selection(self):
        """Run v74's actual top-down selector with property results supplied at its ABI."""
        from hashlib import sha256
        import struct
        from zipfile import ZipFile

        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        import unicorn.arm64_const as arm

        apk = PROJECT / "inputs/quest_pro_v74/filesystem/com.meta.xr/priv-app/VrDriver/VrDriver.apk"
        with ZipFile(apk) as source:
            server = source.read("lib/arm64-v8a/libvrruntimeservice.so")
        self.assertEqual(sha256(server).hexdigest(),
                         "a1f723999c880b1a97f568e4a3687c1b1cfc7cd997506bb8a6f81fd2a8fec882")
        vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        vm.mem_map(0x488000, 4096)
        vm.mem_write(0x488000, server[0x488000:0x489000])
        vm.mem_map(0x10000, 4096)
        for stock, debug, expected in ((None, None, 2), (3, None, 3), (None, 1, 1), (1, None, 1), (1, 2, 2)):
            vm.reg_write(arm.UC_ARM64_REG_X19, 0x10000)
            vm.reg_write(arm.UC_ARM64_REG_X20, 0x10100)
            vm.reg_write(arm.UC_ARM64_REG_W21, int(stock is not None))
            vm.reg_write(arm.UC_ARM64_REG_X0, 0x10200)
            vm.mem_write(0x10100, struct.pack("<I", stock or 0))
            vm.mem_write(0x10200, struct.pack("<IB", debug or 0, debug is not None))
            vm.emu_start(0x488EA8, 0x488EE0, count=16)
            self.assertEqual(struct.unpack("<I", vm.mem_read(0x10004, 4))[0], expected)

    def test_reject_project_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT)

    def test_reject_outside_project(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT.parent / "product-output")

    def test_reject_product_root_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT / "out/product")

    def test_reject_traversal(self):
        with self.assertRaisesRegex(RuntimeError, "escaped"):
            recipe.verified_output(PROJECT / "out/product/../../../unsafe-product")

    def test_accept_fresh_scoped_output(self):
        path = PROJECT / "out/product/unit_test_never_created"
        self.assertEqual(recipe.verified_output(path), path)

    def test_two_removals_only(self):
        before = {"entries": {"a": {"sha256": "1"}, "b": {"sha256": "2"}, "c": {"sha256": "3"}}}
        after = {"entries": {"c": {"sha256": "3"}}}
        self.assertEqual(recipe.tree_diff(before, after), {"removed": ["a", "b"], "added": [], "changed": {}})

    def test_detect_content_change(self):
        before = {"entries": {"a": {"sha256": "1", "mode": 33188}}}
        after = {"entries": {"a": {"sha256": "2", "mode": 33188}}}
        self.assertEqual(recipe.tree_diff(before, after)["changed"], {"a": ["sha256"]})

    def test_detect_metadata_change(self):
        before = {"entries": {"a": {"sha256": "1", "xattrs": {"security.selinux": "same"}}}}
        after = {"entries": {"a": {"sha256": "1", "xattrs": {}}}}
        self.assertEqual(recipe.tree_diff(before, after)["changed"], {"a": ["xattrs"]})

    def test_pin_missing_source_fails(self):
        with self.assertRaisesRegex(RuntimeError, "Missing input"):
            recipe.verify_pins(HERE / "missing-input.img", HERE / "missing-reference.img", HERE, HERE)

    def test_reference_is_optional(self):
        args = recipe.parse_arguments(["--source", "original.img", "--toolchain", "tools", "--ext4-module", "reader", "--output", "out/product/test"])
        self.assertIsNone(args.reference)

    def test_reference_is_explicit_only(self):
        args = recipe.parse_arguments(["--source", "original.img", "--toolchain", "tools", "--ext4-module", "reader", "--output", "out/product/test", "--reference", "comparison.img"])
        self.assertEqual(args.reference, Path("comparison.img"))

    def test_require_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "test failure"):
            recipe.require(False, "test failure")


if __name__ == "__main__":
    unittest.main(verbosity=2)
