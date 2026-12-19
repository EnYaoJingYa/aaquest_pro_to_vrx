"""Synthetic checks for cross-index alias and bounded Product evidence logic."""
from __future__ import annotations

import unittest

from check_super_slot_coverage import compare_ranges, product_compare


def _row(name: str, extents: list[tuple[int, int | None]]) -> dict:
    logical = 0
    entries = []
    for size, location in extents:
        item = {"type": "zero" if location is None else "linear", "bytes": size,
                "logical_offset_bytes": logical}
        if location is not None:
            item.update(backing_device="super", physical_offset_bytes=location)
        logical += size
        entries.append(item)
    return {"name": name, "bytes": logical, "extents": entries}


def _layout(*rows: dict) -> dict:
    return {"backing_devices": [{"name": "super", "bytes": 1024}], "logical_partitions": list(rows)}


class CoverageMatrixTests(unittest.TestCase):
    """Prove the interval treatment without reading any real partition content."""

    def test_range_overlap_lists_multiple_b_owners_only_in_intersection(self) -> None:
        a = _layout(_row("system_a", [(32, 96)]))
        b = _layout(_row("system_b", [(16, 96)]), _row("product_b", [(8, 116)]))
        data = compare_ranges(a, b, 32, 1024, 1, {"system_a"}, {"system_b", "product_b"})["system_a"]
        self.assertEqual(data["overlap_with_b_table_bytes_by_mapping"], {"system_b": 16, "product_b": 8})
        self.assertEqual(data["physical_bytes_not_aliased_in_b_table"], 8)
        self.assertFalse(data["independent_a_payload_verified"])

    def test_touching_endpoints_and_zero_are_not_aliasing(self) -> None:
        a = _layout(_row("system_a", [(4, 64), (8, None)]))
        b = _layout(_row("system_b", [(4, 68)]))
        data = compare_ranges(a, b, 32, 1024, 1, {"system_a"}, {"system_b"})["system_a"]
        self.assertEqual(data["physical_bytes_aliased_across_tables"], 0)
        self.assertEqual(data["zero_extent_bytes"], 8)
        self.assertEqual(data["payload_status"], "not_read_no_alias_found_metadata_only")

    def test_reject_malformed_overlapping_within_one_table(self) -> None:
        a = _layout(_row("system_a", [(12, 64)]))
        b = _layout(_row("system_b", [(16, 60)]), _row("product_b", [(8, 72)]))
        with self.assertRaisesRegex(ValueError, "Overlapping physical ranges"):
            compare_ranges(a, b, 32, 1024, 1, {"system_a"}, {"system_b", "product_b"})

    def test_missing_required_slot_row_is_not_complete(self) -> None:
        a, b = _layout(), _layout(_row("system_b", [(1, 64)]))
        with self.assertRaisesRegex(ValueError, "Required A/B logical rows absent"):
            compare_ranges(a, b, 32, 1024, 1, {"system_a"}, {"system_b"})

    def test_product_same_length_different_sha_does_not_pass(self) -> None:
        base = {"base_sha256": "a" * 64, "logical_bytes": 42, "candidate_sha256": "b" * 64,
                "candidate_bytes": 42, "candidate_matches_base_bytes": False}
        built = {"candidate_sha256": "b" * 64, "candidate_bytes": 42, "reference_compared": False,
                 "deployable": False, "status": "bounded_recipe_passed_not_v365_release"}
        result = product_compare(base, ("b" * 64, 42), built)
        self.assertTrue(result["matches_readback_b_base_size"])
        self.assertFalse(result["matches_readback_b_base_sha256"])
        self.assertFalse(result["full_partition_release_verified"])

    def test_product_wrong_actual_checksum_rejected(self) -> None:
        base = {"base_sha256": "a" * 64, "logical_bytes": 42, "candidate_sha256": "b" * 64,
                "candidate_bytes": 42, "candidate_matches_base_bytes": False}
        with self.assertRaisesRegex(ValueError, "Clean build, current candidate"):
            product_compare(base, ("c" * 64, 42), {"candidate_sha256": "b" * 64, "candidate_bytes": 42})


if __name__ == "__main__":
    unittest.main(verbosity=2)
