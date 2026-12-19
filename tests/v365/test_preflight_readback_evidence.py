"""Preflight keeps prior readback evidence distinct from full active acceptance."""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from preflight_readback_evidence import PINS, summarize
from check_package_inputs import inspect


class ReadbackEvidenceTests(unittest.TestCase):
    """Read only reviewed small receipts; never open a raw readback or image."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="readback_preflight_fixture_", dir=HERE)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def copy_receipts(self) -> None:
        for relative, _ in PINS.values():
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)

    def test_reviewed_receipts_summarized_without_full_readiness(self) -> None:
        self.copy_receipts()
        report = inspect(self.root, device_label="fixture-vrx", slot="_b")
        measured = report["offline_manual_readback"]
        self.assertEqual(measured["geometry"]["gpt_lun_indices_with_primary_backup_checks"], list(range(6)))
        self.assertEqual(measured["geometry"]["gpt_allowlisted_labels"], 21)
        self.assertEqual(measured["geometry"]["physical_super_bytes"], 6442450944)
        self.assertEqual(measured["b_base"]["measured_partition_count"], 5)
        self.assertEqual(measured["b_base"]["total_logical_bytes"], 3947589632)
        self.assertEqual(measured["a_alias"]["aliased_total_bytes"], 3945771008)
        self.assertEqual(measured["runtime_overlay"]["status"], "not_observed")
        self.assertFalse(measured["raw_dump_read_by_preflight"])
        self.assertFalse(report["current_measurement_contract_valid"])
        self.assertFalse(report["ready_for_independent_full_build"])
        self.assertFalse(report["release_created"])
        issues = {issue["code"]: issue for issue in report["issues"]}
        self.assertEqual(issues["full_active_slot_measurement_unavailable"]["offline_b_base_status"],
                         "verified_five_b_base_hashes_from_offline_readback")
        self.assertEqual(issues["missing_full_active_reference_super_descriptor"]["offline_super_geometry_status"],
                         "verified_offline_gpt_and_super_metadata_only")

    def test_tampered_geometry_rejected_before_summarizing(self) -> None:
        self.copy_receipts()
        file = self.root / PINS["geometry"][0]
        file.write_bytes(file.read_bytes() + b" ")
        data = summarize(self.root)
        self.assertEqual(data["geometry"]["status"], "reviewed_receipt_unavailable_or_invalid")
        self.assertIn("fingerprint differs", data["warnings"][0])

    def test_tampered_b_receipt_does_not_replace_geometry_state(self) -> None:
        self.copy_receipts()
        (self.root / PINS["b_base"][0]).write_text("{}", encoding="utf-8")
        data = summarize(self.root)
        self.assertEqual(data["geometry"]["status"], "verified_offline_gpt_and_super_metadata_only")
        self.assertEqual(data["b_base"]["measured_partition_count"], 0)
        self.assertEqual(data["a_alias"]["status"], "reviewed_receipt_unavailable_or_invalid")

    def test_local_component_receipt_cannot_become_odm_image(self) -> None:
        relative = Path("out/odm/controller-session-local/vrx-controller-session")
        artifact = self.root / relative
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"ELF fixture")
        artifact.with_name("verification.json").write_text(
            '{"status":"byte_exact","sha256":"' + "a" * 64 + '","bytes":11,"device_run":false}',
            encoding="utf-8",
        )
        report = inspect(self.root, mode="components")
        session = next(row for row in report["component_artifacts"] if row["kind"] == "controller_session_component_elf")
        self.assertTrue(session["available"])
        self.assertTrue(session["receipt_size_matches"])
        self.assertFalse(session["receipt_reports_device_run"])
        self.assertFalse(session["full_partition_verified"])
        self.assertEqual(report["verified_full_partition_outputs"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
