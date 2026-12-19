"""Synthetic stock-input validation, never touching real firmware or backups."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import verify_preservation_inputs as lock


class PreservationInputsTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = tempfile.TemporaryDirectory(
            prefix="stock_fixture_", dir=Path(__file__).resolve().parent
        )
        self.addCleanup(fixture.cleanup)
        self.stock = Path(fixture.name)
        self.inventory = []
        for label in lock.ALLOWLIST:
            payload = label.encode("ascii")
            (self.stock / f"{label}.img").write_bytes(payload)
            self.inventory.append(lock.StockInput(label, len(payload), hashlib.sha256(payload).hexdigest()))

    def test_only_allowlisted_files_are_opened(self) -> None:
        (self.stock / "userdata.img").write_bytes(b"fixture marker, not real data")
        with patch.object(lock, "_hash_stock", wraps=lock._hash_stock) as check:
            plan = lock._measure(self.stock, tuple(self.inventory))
        self.assertEqual([p["partition"] for p in plan], list(lock.ALLOWLIST))
        self.assertEqual([c.args[0].name for c in check.call_args_list], [f"{p}.img" for p in lock.ALLOWLIST])

    def test_current_readback_directory_rejected_before_any_access(self) -> None:
        target = self.stock / "vrx_to_quest_Readback"
        with patch.object(lock, "_approved_receipt") as receipt:
            with self.assertRaisesRegex(ValueError, "approved original"):
                lock.verify_explicit_stock(target)
        receipt.assert_not_called()

    def test_missing_or_size_changed_input_never_starts_reading_blobs(self) -> None:
        last = self.stock / f"{lock.ALLOWLIST[-1]}.img"
        last.unlink()
        with patch.object(lock, "_hash_stock") as check:
            with self.assertRaises(FileNotFoundError):
                lock._measure(self.stock, tuple(self.inventory))
            last.write_bytes(b"short")
            with self.assertRaisesRegex(ValueError, "size differs"):
                lock._measure(self.stock, tuple(self.inventory))
        check.assert_not_called()

    def test_corrupt_same_length_blob_rejected(self) -> None:
        first = self.inventory[0]
        (self.stock / f"{first.label}.img").write_bytes(b"z" * first.size)
        with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
            lock._measure(self.stock, tuple(self.inventory))

    def test_hardlink_rejected_before_reading_blobs(self) -> None:
        name = self.stock / f"{lock.ALLOWLIST[-1]}.img"
        os.link(name, self.stock / "another-name.img")
        with patch.object(lock, "_hash_stock") as check:
            with self.assertRaisesRegex(ValueError, "not a link"):
                lock._measure(self.stock, tuple(self.inventory))
        check.assert_not_called()

    def test_malformed_allowlist_cannot_expand_scope(self) -> None:
        extra = lock.StockInput("userdata", 1, "a" * 64)
        with self.assertRaisesRegex(ValueError, "Unapproved partition"):
            lock._measure(self.stock, tuple(self.inventory) + (extra,))

    def test_changed_blob_before_end_of_batch_rejected(self) -> None:
        target = self.stock / f"{lock.ALLOWLIST[0]}.img"
        measure = lock._hash_stock
        def mutate(path, info, item):
            result = measure(path, info, item)
            if item.label == lock.ALLOWLIST[-1]:
                target.write_bytes(b"unexpected fixture change")
            return result
        with patch.object(lock, "_hash_stock", side_effect=mutate):
            with self.assertRaisesRegex(ValueError, "size differs"):
                lock._measure(self.stock, tuple(self.inventory))

    def test_reviewed_receipt_has_exact_stock_only_inventory(self) -> None:
        data = lock._approved_receipt()
        rows = lock._stock_inventory(data)
        self.assertEqual(len(rows), 10)
        self.assertEqual(sum(r.size for r in rows), 597_688_320)
        doc = json.loads(data)
        doc["partitions"][0]["label"] = "userdata"
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            lock._stock_inventory(json.dumps(doc).encode())


if __name__ == "__main__":
    unittest.main(verbosity=2)
