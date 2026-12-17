"""Synthetic checks for the B base-only measurement span guard."""
from __future__ import annotations

import copy
import hashlib
import io
import sys
import unittest

sys.dont_write_bytecode = True
from measure_readback_b_base import PARTITIONS, _choose, _digest_extents


class RangeGuardTests(unittest.TestCase):
    """Check exact read spans through a synthetic bounded stream."""

    def setUp(self) -> None:
        self.sha = "a" * 64
        self.lengths = {name + "_b": 3 for name in PARTITIONS}
        parts = [{"name": name + "_b", "bytes": 3, "extents": [
            {"type": "linear", "bytes": 2, "logical_offset_bytes": 0,
             "physical_offset_bytes": 512 + index * 4, "backing_device": "super"},
            {"type": "zero", "bytes": 1, "logical_offset_bytes": 2},
        ]} for index, name in enumerate(PARTITIONS)]
        parts.append({"name": "product_b-cow", "bytes": 128, "extents": []})
        b = {"metadata_index": 1, "primary_backup_identical": True, "metadata_tables_sha256": self.sha,
             "backing_devices": [{"name": "super", "bytes": 1024, "first_logical_sector": 1}],
             "logical_partitions": parts}
        first = copy.deepcopy(b)
        first["metadata_index"] = 0
        self.metadata = {"image_bytes": 1024, "block_bytes": 1, "metadata_reserved_prefix_bytes": 490,
                         "layouts_by_metadata_index": [first, b]}

    def update_both_extent_maps(self, field: str, value: object) -> None:
        for layout in self.metadata["layouts_by_metadata_index"]:
            layout["logical_partitions"][0]["extents"][0][field] = value

    def test_exact_known_regions_and_zero_without_cow_read(self) -> None:
        selected, excluded = _choose(self.metadata, self.sha, self.lengths)
        self.assertEqual(excluded, ["product_b-cow"])
        self.assertNotIn("product_b-cow", selected)
        stream = io.BytesIO(bytes(512) + b"AB" + b"ignore")
        result = _digest_extents(stream, selected["system_b"], chunk_bytes=1)
        self.assertEqual(result, (hashlib.sha256(b"AB\x00").hexdigest(), 3, 2))
        self.assertEqual(stream.tell(), 514)

    def test_reject_wrong_reference_and_size(self) -> None:
        with self.assertRaisesRegex(ValueError, "not the independently reviewed|Not the independently reviewed"):
            _choose(self.metadata, "b" * 64, self.lengths)
        lengths = {**self.lengths, "system_b": 4}
        with self.assertRaisesRegex(ValueError, "expected B size mismatch"):
            _choose(self.metadata, self.sha, lengths)

    def test_reject_out_of_bounds_linear(self) -> None:
        self.update_both_extent_maps("physical_offset_bytes", 1023)
        with self.assertRaisesRegex(ValueError, "invalid linear extent"):
            _choose(self.metadata, self.sha, self.lengths)

    def test_reject_unknown_extent(self) -> None:
        self.update_both_extent_maps("type", "cow")
        with self.assertRaisesRegex(ValueError, "unsupported extent type"):
            _choose(self.metadata, self.sha, self.lengths)

    def test_short_read_is_not_a_hash_receipt(self) -> None:
        with self.assertRaisesRegex(ValueError, "Short read"):
            _digest_extents(io.BytesIO(b"x"), [{"type": "linear", "bytes": 2, "physical_offset_bytes": 0}], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
