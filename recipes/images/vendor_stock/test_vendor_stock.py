"""Test historical metadata evidence and portable input selection with synthetic files."""
from copy import deepcopy
import hashlib
import io
from pathlib import Path
import tempfile
import unittest

from build_vendor_stock import (
    STOCK_B_TABLE_SHA,
    STOCK_SUPER_BYTES,
    STOCK_SOURCE,
    STOCK_VENDOR_BYTES,
    STOCK_VENDOR_START,
    copy_and_hash,
    select_stock_extent,
    verified_stock_input,
)


def fixture() -> dict:
    return {"image_bytes": STOCK_SUPER_BYTES, "block_bytes": 4096, "metadata_reserved_prefix_bytes": 32768,
            "layouts_by_metadata_index": [{"metadata_index": 1, "primary_backup_identical": True,
            "metadata_tables_sha256": STOCK_B_TABLE_SHA, "logical_partitions": [{"name": "vendor_b",
            "bytes": STOCK_VENDOR_BYTES, "group": "qti_dynamic_partitions_b", "attributes_raw": 5,
            "extents": [{"logical_offset_bytes": 0, "bytes": STOCK_VENDOR_BYTES, "type": "linear",
                         "backing_device": "super", "physical_offset_bytes": STOCK_VENDOR_START}]}]}]}


class StockBuildTests(unittest.TestCase):
    def test_stock_descriptor(self) -> None:
        evidence = fixture()
        self.assertEqual(select_stock_extent(evidence)["physical_offset_bytes"], STOCK_VENDOR_START)

    def test_original_slot_only(self) -> None:
        evidence = fixture()
        evidence["layouts_by_metadata_index"][0]["metadata_index"] = 0
        with self.assertRaisesRegex(ValueError, "B metadata"):
            select_stock_extent(evidence)

    def test_current_backup_table_not_a_build_input(self) -> None:
        evidence = fixture()
        # Match the length and physical offset, but fail the independently pinned table.
        evidence["layouts_by_metadata_index"][0]["metadata_tables_sha256"] = "b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb"
        with self.assertRaisesRegex(ValueError, "not the pinned original"):
            select_stock_extent(evidence)

    def test_does_not_accept_duplicate_rows(self) -> None:
        evidence = fixture()
        rows = evidence["layouts_by_metadata_index"][0]["logical_partitions"]
        rows.append(deepcopy(rows[0]))
        with self.assertRaisesRegex(ValueError, "mapping missing or ambiguous"):
            select_stock_extent(evidence)

    def test_moved_offset_fails(self) -> None:
        evidence = fixture()
        evidence["layouts_by_metadata_index"][0]["logical_partitions"][0]["extents"][0]["physical_offset_bytes"] -= 4096
        with self.assertRaisesRegex(ValueError, "Unexpected original vendor"):
            select_stock_extent(evidence)

    def test_rejects_primary_backup_disagreement(self) -> None:
        evidence = fixture()
        evidence["layouts_by_metadata_index"][0]["primary_backup_identical"] = False
        with self.assertRaisesRegex(ValueError, "not the pinned original"):
            select_stock_extent(evidence)

    def test_exact_window_and_no_extra_bytes(self) -> None:
        output = io.BytesIO()
        result = copy_and_hash(io.BytesIO(b"privateXYZprivate"), output, 7, 3)
        self.assertEqual(output.getvalue(), b"XYZ")
        self.assertEqual(result, hashlib.sha256(b"XYZ").hexdigest())

    def test_digest_only_window(self) -> None:
        self.assertEqual(copy_and_hash(io.BytesIO(b"privateXYZprivate"), None, 7, 3),
                         hashlib.sha256(b"XYZ").hexdigest())

    def test_bad_ranges(self) -> None:
        for start, count in ((-1, 2), (1, 0), (3, 2)):
            with self.subTest(start=start, count=count), self.assertRaises(ValueError):
                copy_and_hash(io.BytesIO(b"XYZ"), io.BytesIO(), start, count)


class PortableOriginalTests(unittest.TestCase):
    """Use no original image, preexisting outputs, readback or device."""

    SAMPLE = b"ordinary synthetic vendor fixture\n" * 128
    PIN = hashlib.sha256(SAMPLE).hexdigest()

    @classmethod
    def make_stock(cls, project: Path, data: bytes) -> Path:
        source = project / STOCK_SOURCE
        source.parent.mkdir(parents=True)
        source.write_bytes(data)
        return source

    def test_same_pinned_content_after_relocation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="portable-vendor-") as root:
            base = Path(root).resolve(strict=True)
            for location in ("machine-one/a", "moved/machine-two/b/c"):
                with self.subTest(location=location):
                    project = base / location
                    self.make_stock(project, self.SAMPLE)
                    with verified_stock_input(project, len(self.SAMPLE), self.PIN) as source:
                        target = io.BytesIO()
                        self.assertEqual(copy_and_hash(source, target, 0, len(self.SAMPLE)), self.PIN)
                        self.assertEqual(target.getvalue(), self.SAMPLE)

    def test_rejected_hash_and_short_length_never_yield_input(self) -> None:
        cases = ((self.SAMPLE[:-1], "length"), (self.SAMPLE[:-1] + b"X", "SHA-256"))
        with tempfile.TemporaryDirectory(prefix="portable-vendor-") as root:
            base = Path(root).resolve(strict=True)
            for index, (content, label) in enumerate(cases):
                with self.subTest(invalid=label):
                    project = base / str(index)
                    self.make_stock(project, content)
                    with self.assertRaisesRegex(ValueError, label):
                        with verified_stock_input(project, len(self.SAMPLE), self.PIN):
                            self.fail("Unverified input became available")

    def test_legacy_external_super_is_not_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="portable-vendor-") as root:
            base = Path(root).resolve(strict=True)
            project = base / "a" / "b" / "project"
            project.mkdir(parents=True)
            obsolete = base / "vrx_device_firmware_backup/GeekFlashTool_Readback_20261116195558772/super.img"
            obsolete.parent.mkdir(parents=True)
            obsolete.write_bytes(self.SAMPLE)
            with self.assertRaises(FileNotFoundError):
                with verified_stock_input(project, len(self.SAMPLE), self.PIN):
                    self.fail("Legacy whole super was accepted")


if __name__ == "__main__":
    unittest.main()