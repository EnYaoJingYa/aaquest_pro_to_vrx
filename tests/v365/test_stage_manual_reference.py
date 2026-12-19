"""Offline checks using small synthetic files under the ignored reference directory."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "tools")]
import measure_readback_b_base as measure
import stage_manual_reference as manual
import verify_odm_b_readback as odm


class DefaultPathTests(unittest.TestCase):
    def test_project_relative_defaults_and_receipt(self):
        receipt = json.loads((HERE / "readback_b_base_receipt.json").read_bytes())
        self.assertEqual(odm.READBACK, manual.TARGET)
        self.assertEqual(measure.PROJECT / measure.READBACK, manual.TARGET)
        self.assertEqual(manual.SIZE, receipt["source_bytes"])
        self.assertEqual(manual.MTIME_NS, receipt["readback_mtime_ns"])
        self.assertEqual(odm.TABLE_SHA, receipt["approved_metadata_tables_sha256"])

    def test_acceptance_ignores_old_candidates_but_checks_each_base(self):
        measured = json.loads((HERE / "readback_b_base_receipt.json").read_bytes())
        with patch.object(measure, "inspect_regular_b_base", return_value=measured):
            measured["partitions"]["product_b"]["candidate_matches_base_bytes"] = True
            self.assertEqual(len(manual.check_base()["base_sha256"]), 5)
            for name, row in measured["partitions"].items():
                with self.subTest(partition=name), patch.dict(row, base_sha256="0" * 64):
                    with self.assertRaisesRegex(ValueError, name):
                        manual.check_base()


class ManualReferenceTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / "reference/local"
        manual.directory(parent, create=True)
        temp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / manual.CAPTURE / "super.img"
        self.source.parent.mkdir()
        self.payload = b"synthetic manual reference"
        self.source.write_bytes(self.payload)
        self.target = Path(temp.name) / "local" / "super.img"
        pins = patch.multiple(manual, TARGET=self.target, SIZE=len(self.payload),
                              SHA256=hashlib.sha256(self.payload).hexdigest(),
                              MTIME_NS=self.source.stat().st_mtime_ns)
        pins.start()
        self.addCleanup(pins.stop)

    def test_local_check_needs_no_original(self):
        self.assertEqual(manual.stage(self.source), "staged_and_verified")
        self.assertEqual(manual.stage(self.source), "verified")
        self.assertFalse(self.target.samefile(self.source))
        self.assertEqual(self.source.read_bytes(), self.payload)
        self.source.unlink()
        self.assertEqual(manual.stage(None), "verified")

    def test_wrong_source_not_published(self):
        with patch.object(manual, "SHA256", "0" * 64):
            with self.assertRaises(ValueError):
                manual.stage(self.source)
        self.assertFalse(self.target.exists())

    def test_reject_existing_mismatch_without_overwrite(self):
        manual.stage(self.source)
        other = b"x" * len(self.payload)
        self.target.write_bytes(other)
        with self.assertRaises(ValueError):
            manual.stage(self.source)
        self.assertEqual(self.target.read_bytes(), other)

    def test_missing_local_does_not_fall_back(self):
        with self.assertRaises(FileNotFoundError):
            manual.stage(None)


if __name__ == "__main__":
    unittest.main()
