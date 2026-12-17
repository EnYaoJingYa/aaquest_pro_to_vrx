"""Safety and comparison unit tests; no image or device is opened or written."""
from pathlib import Path
import importlib.util
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("product_recipe", HERE / "build_product.py")
assert SPEC and SPEC.loader
recipe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recipe)
PROJECT = HERE.parents[2]


class ProductRecipeTests(unittest.TestCase):
    """Exercise fail-closed output checks and exact semantic differences."""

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
