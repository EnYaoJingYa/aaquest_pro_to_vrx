"""Synthetic offline-only tests for the current active-slot comparison contract."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from verify_active_slot import EVIDENCE_TYPE, FS_FORMAT, main, verify_active_slot
from verify_package_images import PARTITIONS

HERE = Path(__file__).resolve().parent
DEVICE = "vrx-test-only"
SLOT = "_b"


def _digest(data: bytes) -> dict[str, Any]:
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class ActiveSlotTests(unittest.TestCase):
    """Exercise untrusted receipt parsing and scoped byte comparison."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="synthetic_active_slot_", dir=HERE)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir()
        self.reference = self.root / "measurement.json"
        self.coverage = self.root / "coverage.json"
        self.layout = self.root / "candidate-layout.json"
        self.preserved = self.root / "preserved"
        self.preserved.mkdir()
        self.inventory: dict[str, Any] = {
            "schema": 1, "scope": "full_system_partitions",
            "excluded": ["persist", "userdata", "metadata"],
            "partitions": {
                **{name: {"role": "reconstruct", "slot_mode": "active", "storage": "super_logical"}
                   for name in PARTITIONS},
                "boot": {"role": "byte_preserve", "slot_mode": "active", "storage": "direct"},
            },
        }
        self.geometry: dict[str, Any] = {
            "scope": "active_slot_logical_geometry", "slot": SLOT,
            "block_bytes": 512, "metadata_slots": 3,
            "backing_devices_bytes": {"super": 16384}, "groups_max_bytes": {"dynamic_b": 8192},
            "logical_partitions": {name + SLOT: {"group": "dynamic_b", "bytes": 512}
                                   for name in PARTITIONS},
        }
        self.document: dict[str, Any] = {
            "schema": 1,
            "evidence_type": EVIDENCE_TYPE,
            "identity_before": {"device_label": DEVICE, "slot": SLOT},
            "identity_after": {"device_label": DEVICE, "slot": SLOT},
            "partitions": {},
            "super_layout": self.geometry,
        }
        boot = b"synthetic unaffected boot bytes"
        self.document["partitions"]["boot"] = {
            "label": "boot_b", "logical_size_bytes": len(boot), "raw_logical": _digest(boot),
        }
        (self.preserved / "boot.img").write_bytes(boot)
        self.candidate_geometry = json.loads(json.dumps(self.geometry))
        for name in PARTITIONS:
            seed = (name + " synthetic reference").encode()
            payload = seed.ljust(512, b"\x00")
            self.document["partitions"][name] = {
                "label": f"{name}_b",
                "logical_size_bytes": len(payload),
                "raw_logical": _digest(payload),
                "backing_allocated_bytes": 4096,
            }
            (self.artifacts / f"{name}.img").write_bytes(payload)

    def save(self) -> None:
        self.reference.write_text(json.dumps(self.document), encoding="utf-8")
        self.coverage.write_text(json.dumps(self.inventory), encoding="utf-8")
        self.layout.write_text(json.dumps(self.candidate_geometry), encoding="utf-8")

    def compare(self, scope: str = "raw_logical", label: str = DEVICE, slot: str = SLOT) -> dict[str, Any]:
        self.save()
        return verify_active_slot(self.reference, self.artifacts, label, slot, scope,
                                  coverage=self.coverage, layout=self.layout, preserved=self.preserved)

    def assert_rejected(self, report: dict[str, Any], cause: str) -> None:
        self.assertEqual(report["status"], "rejected")
        self.assertFalse(report["comparison_pass"])
        self.assertIn(cause, json.dumps(report))

    def test_full_logical_match_does_not_imply_flash_or_runtime(self) -> None:
        result = self.compare()
        self.assertTrue(result["raw_logical_byte_match"])
        for flag in ("fresh_source_build_verified", "active_device_reauthenticated", "super_layout_verified",
                     "preserved_partitions_verified", "runtime_behavior_verified", "complete_delivery_verified",
                     "compared_to_historical_package"):
            self.assertFalse(result[flag])
        self.assertEqual(result["partitions"]["system"]["backing_allocated_bytes_not_compared"], 4096)
        self.assertTrue(result["super_logical_geometry_match"])
        self.assertTrue(result["byte_preserve_artifacts_match"])
        self.assertEqual(result["partitions"]["boot"]["release_role"], "byte_preserve")

    def test_wrong_device_is_rejected(self) -> None:
        self.assert_rejected(self.compare(label="different-vrx"), "identity or slot changed")

    def test_wrong_slot_is_rejected(self) -> None:
        self.assert_rejected(self.compare(slot="_a"), "identity or slot changed")

    def test_slot_flip_in_capture_is_rejected(self) -> None:
        self.document["identity_after"]["slot"] = "_a"
        self.assert_rejected(self.compare(), "identity or slot changed")

    def test_different_partition_label_is_rejected(self) -> None:
        self.document["partitions"]["odm"]["label"] = "odm_a"
        self.assert_rejected(self.compare(), "partition label does not match")

    def test_package_reference_is_rejected(self) -> None:
        self.document["evidence_type"] = "historical_v365_image_manifest"
        self.assert_rejected(self.compare(), "not an independently collected")

    def test_partition_missing_is_rejected(self) -> None:
        del self.document["partitions"]["vendor"]
        self.assert_rejected(self.compare(), "coverage differs from independent full-system inventory")

    def test_unavailable_receipt_is_rejected(self) -> None:
        self.save()
        report = verify_active_slot(self.root / "absent.json", self.artifacts, DEVICE, SLOT,
                                    coverage=self.coverage, layout=self.layout)
        self.assert_rejected(report, "reference_unusable")

    def test_unavailable_hash_is_rejected(self) -> None:
        del self.document["partitions"]["product"]["raw_logical"]
        self.assert_rejected(self.compare(), "raw_logical reference measurement unavailable")

    def test_missing_image_is_rejected(self) -> None:
        (self.artifacts / "product.img").unlink()
        self.assert_rejected(self.compare(), "artifact_unavailable")

    def test_unmodified_length_but_different_content_rejected(self) -> None:
        path = self.artifacts / "system.img"
        original = path.read_bytes()
        path.write_bytes(b"X" + original[1:])
        self.assert_rejected(self.compare(), "sha256_mismatch")

    def test_different_padding_cannot_satisfy_raw_logical_bytes(self) -> None:
        path = self.artifacts / "system.img"
        data = path.read_bytes()
        path.write_bytes(data + b"\x00")
        self.assert_rejected(self.compare(), "size_mismatch")

    def test_full_logical_receipt_must_cover_full_length(self) -> None:
        self.geometry["logical_partitions"]["system_b"]["bytes"] += 512
        self.document["partitions"]["system"]["logical_size_bytes"] += 512
        self.assert_rejected(self.compare(), "include the whole logical partition")

    def test_prefix_does_not_pass_full_raw_gate(self) -> None:
        for name in PARTITIONS:
            record = self.document["partitions"][name]
            record.pop("raw_logical")
            path = self.artifacts / f"{name}.img"
            prefix = path.read_bytes()[:-9]
            record["raw_payload_prefix"] = _digest(prefix)
            path.write_bytes(prefix)
        prefix_result = self.compare("raw_payload_prefix")
        self.assertTrue(prefix_result["payload_prefix_only_match"])
        self.assertFalse(prefix_result["raw_logical_byte_match"])
        self.assertEqual(prefix_result["partitions"]["system"]["unmeasured_logical_tail_bytes"], 9)
        self.assert_rejected(self.compare(), "raw_logical reference measurement unavailable")

    def test_filesystem_comparison_never_implies_raw_equal(self) -> None:
        for name in PARTITIONS:
            data = json.dumps({"synthetic_manifest_for": name}, sort_keys=True).encode()
            self.document["partitions"][name]["filesystem"] = {"format": FS_FORMAT, **_digest(data)}
            self.document["partitions"][name].pop("raw_logical")
            (self.artifacts / f"{name}.fs.json").write_bytes(data)
        result = self.compare("filesystem")
        self.assertTrue(result["filesystem_manifest_only_match"])
        self.assertFalse(result["raw_logical_byte_match"])
        self.assert_rejected(self.compare(), "raw_logical reference measurement unavailable")

    def test_missing_sixth_partition_fails_even_if_five_images_match(self) -> None:
        del self.document["partitions"]["boot"]
        self.assert_rejected(self.compare(), "coverage differs from independent full-system inventory")

    def test_retained_partition_mismatch_fails(self) -> None:
        (self.preserved / "boot.img").write_bytes(b"wrong preserved bytes")
        self.assert_rejected(self.compare(), "sha256_mismatch")

    def test_sensitive_partition_scope_is_rejected(self) -> None:
        self.inventory["partitions"]["persist"] = {
            "role": "byte_preserve", "slot_mode": "shared", "storage": "direct",
        }
        self.assert_rejected(self.compare(), "Sensitive, explicitly excluded or geometry-only partition")

    def test_layout_mismatch_fails_even_when_partitions_match(self) -> None:
        self.candidate_geometry["metadata_slots"] = 2
        result = self.compare()
        self.assert_rejected(result, "super_logical_geometry_mismatch")
        self.assertTrue(result["raw_logical_byte_match"])

    def test_missing_layout_fails_even_when_partitions_match(self) -> None:
        self.save()
        self.layout.unlink()
        result = verify_active_slot(self.reference, self.artifacts, DEVICE, SLOT,
                                    coverage=self.coverage, layout=self.layout, preserved=self.preserved)
        self.assert_rejected(result, "candidate_super_layout_unusable")

    def test_missing_receipt_cli_returns_nonzero(self) -> None:
        self.save()
        self.reference.unlink()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = main(["--reference", str(self.reference), "--artifacts-dir", str(self.artifacts),
                         "--device-label", DEVICE, "--slot", SLOT, "--inventory", str(self.coverage),
                         "--candidate-layout", str(self.layout)])
        self.assertEqual(code, 1)
        self.assertIn("reference_unusable", json.loads(output.getvalue())["errors"][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
