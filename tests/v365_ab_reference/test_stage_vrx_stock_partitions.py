"""Synthetic checks for staging unchanged stock ROM partitions."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).absolute().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "stock_stage", ROOT / "tools/stage_vrx_stock_partitions.py"
)
stage_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stage_tool)


class StockStageTests(unittest.TestCase):
    def test_inventory_covers_twenty_unique_stock_slots(self):
        rows = stage_tool.manifest_inventory()
        self.assertEqual(len({row.label for row in rows}), 20)
        self.assertIn('vm-system_b', {row.label for row in rows})

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "original.img"
            output = Path(folder) / "output.img"
            payload = b"original bytes"
            source.write_bytes(payload)
            item = stage_tool.stock.StockInput(
                "boot_a", len(payload), hashlib.sha256(payload).hexdigest()
            )
            stage_tool.copy_verified(source, output, item)
            self.assertEqual(output.read_bytes(), payload)
            self.assertNotEqual(source.stat().st_ino, output.stat().st_ino)
            with self.assertRaises(FileExistsError):
                stage_tool.copy_verified(source, output, item)

    def test_fail_on_truncated_input_without_output(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "original.img"
            output = Path(folder) / "output.img"
            source.write_bytes(b"x")
            item = stage_tool.stock.StockInput("boot_a", 2, "0" * 64)
            with self.assertRaisesRegex(ValueError, "size differs"):
                stage_tool.copy_verified(source, output, item)
            self.assertFalse(output.exists())

    def test_failed_run_cannot_publish_a_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data_dir = root / "original"
            data_dir.mkdir()
            out = root / "out"
            out.mkdir()
            label = "boot_a"
            (data_dir / f"{label}.img").write_bytes(b"wrong")
            bad_hash_item = stage_tool.stock.StockInput(label, 5, "0" * 64)
            with (
                patch.object(stage_tool, "ROOT", root),
                patch.object(stage_tool.stock, "STOCK_DIR", data_dir),
                patch.object(stage_tool, "manifest_inventory", return_value=(bad_hash_item,)),
            ):
                with self.assertRaisesRegex(ValueError, "integrity check"):
                    stage_tool.stage("stock-fixture")
            self.assertFalse((out / "stock-fixture/result.json").exists())


if __name__ == "__main__":
    unittest.main()
