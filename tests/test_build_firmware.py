"""Exercise Virtual A/B placement without reading firmware."""
import sys
import json
import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import build_firmware as fw


class PlacementTests(unittest.TestCase):
    def test_default_only_exports_changed_images(self):
        with tempfile.TemporaryDirectory(dir=fw.ROOT) as folder:
            root = Path(folder)
            image = root / "fixture.img"
            image.write_bytes(b"fixture")
            source = image, fw.digest(image), image.stat().st_size

            def assemble(path, *args):
                path.write_bytes(b"super")
                return {"sha256": fw.digest(path)}

            baseline = {f"vrx_1154/partitions/vrx_{key}.img": {"sha256": source[1]} for key in fw.IMAGES}
            baseline["vrx_1154/partitions/vrx_product_b.img"]["sha256"] = "0" * 64
            stock = {"sha256": "0" * 64}

            with (patch.object(fw, "ROOT", root), patch.object(fw.factory, "BLOBS", root),
                  patch.object(fw.factory, "SUPER", image.name),
                  patch.object(fw.factory, "factory_lock", return_value={"originals": {image.name: stock}}),
                  patch.object(fw.factory, "partition_pins", return_value=baseline),
                  patch.object(fw.factory, "verify_file"), patch.object(fw.lp, "inspect_stock_metadata"),
                  patch.object(fw, "generated_image", return_value=source),
                  patch.object(fw, "build_super", side_effect=assemble),
                  patch.object(fw.archive, "archive") as archive):
                dest = fw.build("test", "b", True)
                archive.assert_not_called()
                self.assertEqual({p.name for p in dest.glob("*.img")},
                                 {"product.img", "super.img"})
                stock["sha256"] = fw.digest(dest / "super.img")
                baseline["vrx_1154/partitions/vrx_product_b.img"]["sha256"] = source[1]
                same = fw.build("same", "b", True)
                self.assertFalse(list(same.glob("*.img")))
                self.assertTrue((fw.build("explicit", "b", False) / "super.img").is_file())
                with patch.object(fw.archive, "archive", side_effect=RuntimeError("stock requested")):
                    with self.assertRaisesRegex(RuntimeError, "stock requested"):
                        fw.build("stock", "b", True, include_stock=True)

    def test_export_and_super_input_reject_stale_odm(self):
        with tempfile.TemporaryDirectory(dir=fw.ROOT) as folder, patch.object(fw, "ROOT", Path(folder)):
            src = Path(folder) / "out/odm_b/source-display"
            src.mkdir(parents=True)
            image = src / "odm.img"
            image.write_bytes(b"fixture")
            pin = fw.digest(image)
            (src / "result.json").write_text(json.dumps(dict(bytes=7, sha256=pin, e2fsck_exit=0)))
            with patch.object(fw, "verify_development", side_effect=ValueError("invalid timing")) as check:
                with self.assertRaisesRegex(ValueError, "invalid timing"):
                    fw.generated_image("display", "odm_b")
                check.assert_called_once_with("odm_b", [src])
            with patch.object(fw, "verify_development", return_value={"outputs": [{"sha256": pin}]}):
                self.assertEqual(fw.generated_image("display", "odm_b"), (image, pin, 7))

    def test_program_filter(self):
        with tempfile.TemporaryDirectory(dir=fw.ROOT) as folder:
            path = Path(folder)
            for i in range(6):
                row = ('<program filename="super.img" label="super" sparse="false" '
                       'file_sector_offset="0" physical_partition_number="0" start_sector="10" '
                       'num_partition_sectors="2" SECTOR_SIZE_IN_BYTES="4096"/>') if not i else ""
                (path / f"rawprogram{i}.xml").write_text(
                    '<data><program filename="persist.img"/>' + row + '</data>')
            with patch.object(fw.archive, "location", side_effect=lambda name: path / name):
                mapping = fw.program_files({"super.img": {"bytes": 8192}})
                self.assertNotIn(b"persist", mapping["rawprogram0.xml"])
                with self.assertRaises(ValueError):
                    fw.program_files({"super.img": {"bytes": 4096}})

    def setUp(self):
        self.sizes = dict.fromkeys(fw.IMAGES, 4096)
        self.template = {
            "groups": [dict(name=s, maximum_bytes=6 * fw.MIB) for s in
                       ("qti_dynamic_partitions_a", "qti_dynamic_partitions_b")],
            "logical_partitions": [dict(name=k[:-1] + s, group="qti_dynamic_partitions_" + s)
                                   for k in self.sizes for s in "ab"],
            "backing_devices": [dict(alignment_bytes=fw.MIB, first_logical_sector=2048, bytes=6 * fw.MIB)],
        }

    def test_virtual_slots(self):
        for slot in "ab":
            parts = fw.layout_for(self.template, slot, self.sizes)["logical_partitions"]
            self.assertEqual(len(parts), 10)
            self.assertEqual([p["bytes"] for p in parts],
                             [4096 if p["name"].endswith(slot) else 0 for p in parts])
            self.assertEqual([e["physical_offset_bytes"] for p in parts for e in p["extents"]],
                             [fw.MIB * i for i in range(1, 6)])
        self.assertNotIn("bytes", self.template["logical_partitions"][0])

    def test_bad_slot_or_partition(self):
        for slot, sizes in [("ab", self.sizes), ("a", {}), ("b", dict(self.sizes, system_b=100))]:
            with self.assertRaises(ValueError):
                fw.layout_for(self.template, slot, sizes)

    def test_group_and_alignment_overflow(self):
        with self.assertRaisesRegex(ValueError, "Group capacity"):
            fw.layout_for(self.template, "a", dict(self.sizes, system_b=6 * fw.MIB))
        self.template["backing_devices"][0]["bytes"] = 5 * fw.MIB
        with self.assertRaisesRegex(ValueError, "Physical super"):
            fw.layout_for(self.template, "b", self.sizes)
