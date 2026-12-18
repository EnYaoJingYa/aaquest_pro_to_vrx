"""Test original metadata pins without device or firmware files."""
from copy import deepcopy
import hashlib
import io
import unittest

from build_vendor_stock import (
    STOCK_B_TABLE_SHA,
    STOCK_SUPER_BYTES,
    STOCK_VENDOR_BYTES,
    STOCK_VENDOR_START,
    copy_and_hash,
    select_stock_extent,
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


if __name__ == "__main__":
    unittest.main()