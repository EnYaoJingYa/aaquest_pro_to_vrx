"""Synthetic allocation checks; no device, real image, metadata or reference is opened."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from assess_stock_layout_growth import EXPECTED, capacity, parse_lengths, report_status

BLOCK = 4096


def layout(empty: int = 2, quota: int = 12) -> tuple[dict, dict]:
    rows = []
    for index, name in enumerate(EXPECTED + ("product_b-cow",)):
        rows.append({"name": name, "bytes": 2 * BLOCK, "group": "cow" if name.endswith("-cow") else "regular",
                     "extents": [{"type": "linear", "bytes": 2 * BLOCK,
                                  "physical_offset_bytes": (1 + index * 2) * BLOCK}]})
    return {"image_bytes": (13 + empty) * BLOCK, "block_bytes": BLOCK}, {
        "logical_partitions": rows, "backing_devices": [{"first_logical_sector": BLOCK // 512}],
        "groups": [{"name": "regular", "maximum_bytes": quota * BLOCK, "used_bytes": 10 * BLOCK},
                   {"name": "cow", "maximum_bytes": 0, "used_bytes": 2 * BLOCK}],
        "metadata_tables_sha256": "a" * 64,
    }


class Inputs(unittest.TestCase):
    def test_parse_multiple_distinct_sizes(self):
        self.assertEqual(parse_lengths(["system_b=8192", "product_b=12288"], BLOCK),
                         {"system_b": 8192, "product_b": 12288})

    def test_reject_invalid_unknown_duplicate_and_unaligned(self):
        for rows in ([], ["product_b=0"], ["product_b=8191"], ["product_b=/fake"],
                     ["product_b=8192", "product_b=12288"], ["product_a=8192"],
                     ["product_b-cow=8192"], ["PRODUCT_B=8192"], ["userdata=8192"]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                parse_lengths(rows, BLOCK)


class Capacity(unittest.TestCase):
    def test_partial_no_blocker_is_incomplete_not_passed(self):
        result = capacity(*layout(), {"product_b": 3 * BLOCK})
        self.assertEqual(report_status(result), 3)
        self.assertFalse(result["required_lengths_complete_for_slot_b"])
        self.assertEqual(len(result["missing_generated_lengths"]), 4)
        self.assertIsNone(result["minimum_extra_backing_bytes_for_complete_input_set"])

    def test_growth_without_reclaiming_cow(self):
        result = capacity(*layout(empty=0), {"product_b": 3 * BLOCK})
        self.assertEqual(report_status(result), 1)
        self.assertEqual(result["original_physical_unallocated_bytes"], 0)
        self.assertEqual(result["cow_physical_bytes_pinned"], 2 * BLOCK)
        self.assertEqual(result["minimum_extra_backing_bytes_from_known_generated_images"], BLOCK)

    def test_shrinking_other_target_does_not_create_capacity(self):
        result = capacity(*layout(empty=0), {"product_b": 3 * BLOCK, "system_b": BLOCK})
        self.assertEqual(result["logical_images"]["system_b"]["shrink_bytes_not_reclaimed"], BLOCK)
        self.assertEqual(result["minimum_extra_backing_bytes_from_known_generated_images"], BLOCK)

    def test_group_quota_can_block_when_physical_room_exists(self):
        result = capacity(*layout(empty=3, quota=10), {"product_b": 3 * BLOCK})
        self.assertEqual(report_status(result), 1)
        self.assertEqual(result["known_blockers"], ["additional_group_quota_required"])
        self.assertEqual(result["minimum_extra_backing_bytes_from_known_generated_images"], 0)
        self.assertEqual(result["groups"]["regular"]["minimum_extra_group_quota_bytes"], BLOCK)

    def test_two_growths_sum_for_complete_set(self):
        lengths = {name: 2 * BLOCK for name in EXPECTED}
        lengths.update(product_b=3 * BLOCK, odm_b=3 * BLOCK)
        result = capacity(*layout(empty=1), lengths)
        self.assertEqual(report_status(result), 1)
        self.assertTrue(result["required_lengths_complete_for_slot_b"])
        self.assertEqual(result["minimum_extra_backing_bytes_for_complete_input_set"], BLOCK)

    def test_complete_arithmetic_only_can_pass(self):
        result = capacity(*layout(), {name: 2 * BLOCK for name in EXPECTED})
        self.assertEqual(report_status(result), 0)
        self.assertFalse(result["flashable"])
        self.assertFalse(result["full_rom"])
        self.assertEqual(result["minimum_extra_backing_bytes_for_complete_input_set"], 0)

    def test_reject_overlap_even_in_cow(self):
        meta, table = layout()
        table["logical_partitions"][-1]["extents"][0]["physical_offset_bytes"] -= BLOCK
        with self.assertRaisesRegex(ValueError, "overlapping"):
            capacity(meta, table, {"product_b": 2 * BLOCK})

    def test_reject_non_linear_selected_stock_coverage(self):
        meta, table = layout()
        table["logical_partitions"][2]["extents"][0]["type"] = "zero"
        with self.assertRaisesRegex(ValueError, "non-linear"):
            capacity(meta, table, {"product_b": 2 * BLOCK})


if __name__ == "__main__":
    unittest.main()
