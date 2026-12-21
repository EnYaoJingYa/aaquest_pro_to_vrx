"""Run publication and cleanup against isolated, tiny fixtures."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_retention as retention


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.out = self.root / "out"

    def build(self, tag, lanes, image=None, fail=False):
        with retention.publication(self.root, tag, lanes, image):
            for path in retention.directories(self.out, dict.fromkeys(retention.slots(lanes, image), tag)):
                path.mkdir(parents=True)
                (path / "artifact").write_text(tag)
            if fail:
                raise RuntimeError("export failed")

    def latest(self):
        return json.loads((self.out / "latest.json").read_text())["latest"]

    def test_replace_only_requested_partition(self):
        self.build("one", ["system-ext-b", "product-b", "firmware-stock"])
        self.build("two", ["system-ext-b"])
        self.assertFalse((self.out / "system_ext_b/source-one").exists())
        self.assertTrue((self.out / "product/source-one/artifact").exists())
        self.assertTrue((self.out / "firmware/one/artifact").exists())
        self.build("three", ["system-ext-b", "product-b", "firmware"])
        self.assertFalse((self.out / "firmware/one").exists())
        self.assertFalse((self.out / "source_build/one").exists())
        self.assertEqual(set(self.latest().values()), {"three"})

    def test_shared_art_lives_until_ext_replaced(self):
        self.build("one", ["system-ext-b", "system-art"])
        self.build("two", ["system-b", "system-art"])
        self.assertTrue((self.out / "system_art/source-one").exists())
        self.build("three", ["system-ext-b", "system-art"])
        self.assertFalse((self.out / "system_art/source-one").exists())
        self.assertTrue((self.out / "system_b/source-two").exists())

    def test_failed_export_keeps_previous_and_unrelated_data(self):
        self.build("one", ["product-b"], "product.img")
        unrelated = self.out / "product/source-manual"
        unrelated.mkdir()
        with self.assertRaisesRegex(RuntimeError, "export failed"):
            self.build("two", ["product-b"], "product_b.img", fail=True)
        self.assertTrue((self.out / "images/one/artifact").exists())
        self.assertFalse((self.out / "images/two").exists())
        self.assertFalse((self.out / "product/source-two").exists())
        self.assertEqual(self.latest()["product-b"], "one")
        self.build("three", ["product-b"], "product_a.img")
        self.assertFalse((self.out / "images/one").exists())
        self.assertTrue(unrelated.exists())
        self.build("four", ["product-b"])
        self.assertFalse((self.out / "images/three").exists())

    def test_conflict_never_erases_preexisting_directory(self):
        path = self.out / "odm_b/source-manual"
        path.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.build("manual", ["odm-b"])
        self.assertTrue(path.exists())

    def test_invalid_tag_cannot_escape(self):
        with self.assertRaisesRegex(ValueError, "Invalid build tag"):
            self.build("../../inputs", ["product-b"])

    def test_refuse_reparse_point_before_recursive_delete(self):
        self.build("one", ["product-b"])
        path = self.out / "product/source-one/artifact"
        with patch.object(Path, "is_symlink", lambda entry: entry == path):
            with self.assertRaisesRegex(ValueError, "Linked output refused"):
                self.build("two", ["product-b"])
        self.assertTrue(path.exists())
        self.assertEqual(self.latest()["product-b"], "two")
        self.build("three", ["product-b"])
        self.assertFalse(path.exists())

    def test_interrupted_build_reclaimed_on_next_start(self):
        self.build("one", ["product-b"])
        partial = self.out / "product/source-two"
        partial.mkdir()
        retention.save(self.out / "latest.json", self.latest(), {"product-b": "two"})
        self.build("three", ["vendor-b"])
        self.assertFalse(partial.exists())
        self.assertTrue((self.out / "product/source-one").exists())

    def test_exclusive_build(self):
        with retention.publication(self.root, "one", ["product-b"], None):
            with self.assertRaises(OSError):
                self.build("two", ["product-b"])

    def test_single_stock_export_does_not_rotate_other_partition(self):
        self.build("one", [], "boot_b.img")
        self.build("two", [], "dtbo_b.img")
        self.build("three", [], "boot_b.img")
        self.assertFalse((self.out / "images/one").exists())
        self.assertTrue((self.out / "images/two").exists())
