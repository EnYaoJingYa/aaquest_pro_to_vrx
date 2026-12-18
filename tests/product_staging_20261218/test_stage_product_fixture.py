"""Synthetic regression tests for non-flashable PRODUCT staging and fit rejection."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from stage_product_fixture import (ALIGNMENT, GAP, HEADER_BYTES, IMAGE_BYTES, INITIAL_DATA,
                                   capacity_from_layout, check_layout, header, manifest, segments)


def fixture() -> tuple[bytearray, bytes, dict]:
    product = bytes(((i % 239) + 1) for i in range(3 * ALIGNMENT))
    doc = manifest(len(product), hashlib.sha256(product).hexdigest(), "a" * 64)
    all_bytes = bytearray(header(doc))
    for row in doc["segments"]:
        start = row["logical_offset_bytes"]
        all_bytes.extend(bytes(row["physical_offset_bytes"] - len(all_bytes)))
        all_bytes.extend(product[start:start + row["bytes"]])
    return all_bytes, product, doc


def layout(product_capacity: int, extra_free: int = 0, fill: bool = True) -> tuple[dict, dict]:
    start = 4096
    limit = start + product_capacity + extra_free
    n = [{"name": "product_b", "group": "b", "bytes": product_capacity,
          "extents": [{"type": "linear", "physical_offset_bytes": start, "bytes": product_capacity}]}]
    if fill and extra_free:
        n += [{"name": "product_b-cow", "group": "cow", "bytes": extra_free,
               "extents": [{"type": "linear", "physical_offset_bytes": start + product_capacity,
                            "bytes": extra_free}]}]
    table = {"metadata_tables_sha256": "a" * 64, "logical_partitions": n,
             "backing_devices": [{"first_logical_sector": 8}],
             "groups": [{"name": "b", "maximum_bytes": limit, "used_bytes": product_capacity}]}
    return {"image_bytes": limit, "file_bytes_read": 24}, table


class FixtureTests(unittest.TestCase):
    def test_cross_extent_read_after_independent_validation(self) -> None:
        packed, expected, doc = fixture()
        view = check_layout(io.BytesIO(packed), len(packed), doc)
        self.assertEqual(view.read(), expected)
        split = doc["segments"][1]["logical_offset_bytes"]
        view.seek(split - 5)
        self.assertEqual(view.peek(10), expected[split - 5:split + 5])
        self.assertEqual(view.tell(), split - 5)
        self.assertEqual(view.read(15), expected[split - 5:split + 10])

    def test_reject_bad_magic(self) -> None:
        packed, _, doc = fixture()
        packed[0] ^= 1
        with self.assertRaisesRegex(ValueError, "Not a host fixture"):
            check_layout(io.BytesIO(packed), len(packed), doc)

    def test_reject_changed_header_padding(self) -> None:
        packed, _, doc = fixture()
        packed[HEADER_BYTES - 1] = 1
        with self.assertRaisesRegex(ValueError, "Invalid header bounds"):
            check_layout(io.BytesIO(packed), len(packed), doc)

    def test_reject_changed_alignment_gap(self) -> None:
        packed, _, doc = fixture()
        packed[INITIAL_DATA + doc["segments"][0]["bytes"] + GAP // 2] = 1
        with self.assertRaisesRegex(ValueError, "Invalid fixture padding"):
            check_layout(io.BytesIO(packed), len(packed), doc)

    def test_reject_tampered_payload(self) -> None:
        packed, _, doc = fixture()
        packed[INITIAL_DATA + 1] ^= 1
        with self.assertRaisesRegex(ValueError, "Staged payload mismatch"):
            check_layout(io.BytesIO(packed), len(packed), doc)

    def test_reject_truncated_or_extended_fixture(self) -> None:
        packed, _, doc = fixture()
        for data in (packed[:-1], packed + b"x"):
            with self.subTest(length=len(data)), self.assertRaisesRegex(ValueError, "Fixture length mismatch"):
                check_layout(io.BytesIO(data), len(data), doc)

    def test_reject_different_driver_receipt(self) -> None:
        packed, _, doc = fixture()
        changed = {**doc, "driver_sha256": "b" * 64}
        with self.assertRaisesRegex(ValueError, "Unexpected or noncanonical"):
            check_layout(io.BytesIO(packed), len(packed), changed)

    def test_reject_misaligned_fixture(self) -> None:
        with self.assertRaisesRegex(ValueError, "Invalid fixture length"):
            segments(2 * ALIGNMENT + 1)


class GeometryTests(unittest.TestCase):
    def test_cow_is_occupied_and_growth_rejected(self) -> None:
        meta, stock = layout(IMAGE_BYTES - 4096, extra_free=32768)
        result = capacity_from_layout(meta, stock)
        self.assertEqual(result["growth_bytes"], 4096)
        self.assertEqual(result["physical_unallocated_bytes"], 0)
        self.assertFalse(result["in_place_possible"])

    def test_identical_size_fits_full_stock(self) -> None:
        meta, stock = layout(IMAGE_BYTES, extra_free=32768)
        self.assertTrue(capacity_from_layout(meta, stock)["in_place_possible"])

    def test_growth_only_if_unallocated_and_adjacent(self) -> None:
        meta, stock = layout(IMAGE_BYTES - 4096, extra_free=32768, fill=False)
        result = capacity_from_layout(meta, stock)
        self.assertEqual(result["adjacent_free_bytes"], 32768)
        self.assertTrue(result["in_place_possible"])

    def test_reject_overlapping_range(self) -> None:
        meta, stock = layout(IMAGE_BYTES, extra_free=32768)
        stock["logical_partitions"][1]["extents"][0]["physical_offset_bytes"] -= 4096
        with self.assertRaisesRegex(ValueError, "Invalid conflicting physical ranges"):
            capacity_from_layout(meta, stock)


if __name__ == "__main__":
    unittest.main()
