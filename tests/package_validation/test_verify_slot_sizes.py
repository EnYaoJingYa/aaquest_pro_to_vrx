"""Synthetic size-only cases; do not access any real images."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
from verify_slot_sizes import LIVE_TYPE, STOCK_TYPE, PARTITIONS, check_sizes

HERE = Path(__file__).resolve().parent


class SlotSizeTests(unittest.TestCase):
    """Exercise validation and make sure candidate checks do not open images."""

    def setUp(self) -> None:
        fixture = tempfile.TemporaryDirectory(prefix="slot_sizes_fixture_", dir=HERE)
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name)
        self.receipt = self.root / "fixture.json"
        self.imgs = self.root / "out" / "images"
        self.imgs.mkdir(parents=True)
        self.doc = {
            "schema": 1,
            "scope": "five_observed_logical_partition_sizes_only",
            "live": {"evidence_type": LIVE_TYPE, "active_slot": "_b", "partition_size_bytes": {}},
            "stock": {"evidence_type": STOCK_TYPE, "build": "1154", "metadata_index": 1,
                      "slot_suffix": "_b", "partition_size_bytes": {}},
        }
        for index, name in enumerate(PARTITIONS, 1):
            self.doc["live"]["partition_size_bytes"][name + "_b"] = index
            self.doc["stock"]["partition_size_bytes"][name + "_b"] = index + 5
            (self.imgs / (name + ".img")).write_bytes(b"x" * index)

    def compare(self, overrides: dict[str, str] | None = None) -> dict:
        self.receipt.write_text(json.dumps(self.doc), encoding="utf-8")
        open_path = Path.open

        def guarded_open(file: Path, *args, **kwargs):
            if file.suffix == ".img":
                self.fail(f"Image content unexpectedly opened: {file}")
            return open_path(file, *args, **kwargs)

        with patch.object(Path, "open", guarded_open):
            return check_sizes(self.root, self.receipt, overrides or {})

    def test_all_size_matches_are_not_raw_or_layout_verification(self) -> None:
        result = self.compare()
        self.assertTrue(result["scoped_candidate_sizes_all_match"])
        self.assertEqual(result["candidate_lengths_matching"], 5)
        for flag in ("sha256_checked", "raw_image_equivalence_verified", "full_system_scope_verified",
                     "current_super_geometry_verified", "release_verified"):
            self.assertFalse(result[flag])

    def test_unchanged_size_with_different_values_still_only_size_matches(self) -> None:
        (self.imgs / "system.img").write_bytes(b"y")
        self.assertTrue(self.compare()["partitions"]["system_b"]["candidate_size_matches_current"])

    def test_size_mismatch(self) -> None:
        (self.imgs / "system.img").write_bytes(b"yy")
        result = self.compare()
        self.assertFalse(result["scoped_candidate_sizes_all_match"])
        self.assertEqual(result["partitions"]["system_b"]["status"], "size_mismatch")

    def test_missing_candidate_preserves_other_observations(self) -> None:
        (self.imgs / "vendor.img").unlink()
        result = self.compare()
        self.assertFalse(result["scoped_candidate_sizes_all_match"])
        self.assertEqual(result["candidate_lengths_checked"], 4)
        self.assertIsNone(result["partitions"]["vendor_b"]["candidate_size_matches_current"])

    def test_reports_stock_delta_separately(self) -> None:
        result = self.compare()
        self.assertEqual(result["partitions"]["odm_b"]["current_minus_stock_bytes"], -5)
        self.assertEqual(result["current_scoped_total_bytes"], 15)
        self.assertEqual(result["stock_scoped_total_bytes"], 40)

    def test_reject_wrong_slot_stock_reference(self) -> None:
        self.doc["stock"]["metadata_index"] = 0
        self.assertFalse(self.compare()["receipt_valid"])

    def test_reject_boolean_size(self) -> None:
        self.doc["live"]["partition_size_bytes"]["system_b"] = True
        self.assertFalse(self.compare()["receipt_valid"])

    def test_nonlocal_candidate_is_unavailable_not_opened(self) -> None:
        result = self.compare({"product": "../private/product.img"})
        self.assertEqual(result["partitions"]["product_b"]["status"], "candidate_unavailable")

    def test_partial_observation_not_a_full_scoped_receipt(self) -> None:
        del self.doc["live"]["partition_size_bytes"]["odm_b"]
        self.assertFalse(self.compare()["receipt_valid"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
