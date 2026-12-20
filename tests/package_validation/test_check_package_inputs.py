"""Synthetic readiness tests; the preflight never executes fixture recipes."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "tools"))
from check_package_inputs import BOUNDED, DEPS, INPUT_LOCK, INVENTORY, MEASUREMENTS, RECIPE_REGISTRY, inspect
from active_slot_coverage import REQUIRED_SYSTEM_FLOOR
from verify_active_slot import EVIDENCE_TYPE

LABEL = "fixture-vrx"
SLOT = "_b"
PARTITIONS = sorted(REQUIRED_SYSTEM_FLOOR)


def identity(data: bytes) -> dict[str, Any]:
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class TestV365Preflight(unittest.TestCase):
    """Use only synthetic data under the dedicated test directory."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="preflight_fixture_", dir=HERE)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def put(self, path: str, data: bytes) -> dict[str, Any]:
        file = self.root / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(data)
        return {"path": path, **identity(data)}

    def json(self, path: str, doc: Any) -> None:
        self.put(path, json.dumps(doc).encode("utf-8"))

    def read(self, path: str) -> Any:
        return json.loads((self.root / path).read_text(encoding="utf-8"))

    def complete_fixture(self) -> None:
        recipes: dict[str, Any] = {}
        dependency_images: dict[str, Any] = {}
        original_rows = []
        source_files = []
        reference_rows = {}
        historical_rows = {}
        tool = self.put("toolchain/local/fake-tool.exe", b"fixture metadata, not executable")
        for name in PARTITIONS:
            source = self.put(f"recipes/images/{name}/build_image.py", b"raise RuntimeError('must never execute')\n")
            original = self.put(f"inputs/vrx_1154/partitions/vrx_{name}_b.img", name.encode())
            recipes[name] = {**source, "output_kind": "raw_logical_partition_image"}
            source_files.append(source)
            original_rows.append({**original, "kind": "vrx_1154_extracted"})
            dependency_images[name] = {
                "originals": [original["path"]], "sources": [source["path"]], "tools": [tool["path"]],
            }
            reference_rows[name] = {
                "label": name + SLOT,
                "logical_size_bytes": 512,
                "raw_logical": identity(name.encode().ljust(512, b"\x00")),
            }
            old = identity(("not current " + name).encode().ljust(512, b"\x00"))
            historical_rows[name] = {"sha256": old["sha256"], "size_bytes": old["bytes"]}
        reference_rows["boot"] = {"label": "boot_b", "logical_size_bytes": 512, "raw_logical": identity(b"B" * 512)}
        self.json("manifests/images-v365.json", {"version": "V365", "images": historical_rows})
        self.json(RECIPE_REGISTRY, {"schema": 1, "target": "V365", "recipes": recipes})
        self.json(INPUT_LOCK, {
            "schema": 1, "target": "V365", "items": [*original_rows, {**tool, "kind": "offline_tool"}],
        })
        self.json(DEPS, {
            "schema": 1, "target": "V365", "source_files": source_files, "images": dependency_images,
        })
        self.json(INVENTORY, {
            "schema": 1, "scope": "full_system_partitions",
            "partitions": {
                **{name: {"role": "reconstruct", "slot_mode": "active", "storage": "super_logical"}
                   for name in PARTITIONS},
                "boot": {"role": "byte_preserve", "slot_mode": "active", "storage": "direct"},
            },
            "excluded": ["persist", "metadata", "userdata"],
        })
        self.json(MEASUREMENTS, {
            "schema": 1, "evidence_type": EVIDENCE_TYPE,
            "identity_before": {"device_label": LABEL, "slot": SLOT},
            "identity_after": {"device_label": LABEL, "slot": SLOT},
            "partitions": reference_rows,
            "super_layout": {
                "scope": "active_slot_logical_geometry", "slot": SLOT, "block_bytes": 512,
                "metadata_slots": 2, "backing_devices_bytes": {"super": 32768},
                "groups_max_bytes": {"system_b": 8192},
                "logical_partitions": {name + SLOT: {"group": "system_b", "bytes": 512} for name in PARTITIONS},
            },
        })

    def run_full(self) -> dict[str, Any]:
        return inspect(self.root, device_label=LABEL, slot=SLOT)

    def assert_blocked(self, report: dict[str, Any], code: str) -> None:
        self.assertEqual(report["status"], "full_preflight_blocked")
        self.assertFalse(report["ready_for_independent_full_build"])
        self.assertIn(code, {issue["code"] for issue in report["issues"]})
        self.assertFalse(report["release_created"])

    def test_complete_synthetic_plan_reports_readiness_only(self) -> None:
        self.complete_fixture()
        report = self.run_full()
        self.assertEqual(report["status"], "preflight_ready_only")
        self.assertTrue(report["ready_for_independent_full_build"])
        self.assertFalse(report["full_build_performed"])
        self.assertFalse(report["release_created"])
        self.assertEqual(report["verified_full_partition_outputs"], [])
        self.assertFalse((self.root / "out" / "images").exists())

    def test_empty_root_lists_all_known_recipe_and_reference_gaps(self) -> None:
        report = self.run_full()
        self.assert_blocked(report, "missing_or_invalid_full_recipe_registry")
        self.assert_blocked(report, "missing_or_invalid_current_scope")
        self.assert_blocked(report, "missing_full_active_reference_super_descriptor")
        self.assert_blocked(report, "missing_or_invalid_production_dependencies")
        names = {issue["partition"] for issue in report["issues"]
                 if issue["code"] == "missing_full_partition_recipe"}
        self.assertEqual(names, REQUIRED_SYSTEM_FLOOR)

    def test_null_scope_never_means_full_scope(self) -> None:
        self.complete_fixture()
        self.json(INVENTORY, None)
        self.assert_blocked(self.run_full(), "missing_or_invalid_current_scope")

    def test_wrong_evidence_type_does_not_substitute_historical_or_stock(self) -> None:
        self.complete_fixture()
        data = self.read(MEASUREMENTS)
        data["evidence_type"] = "stock_reference_super_metadata_only"
        self.json(MEASUREMENTS, data)
        self.assert_blocked(self.run_full(), "full_active_slot_measurement_unavailable")

    def test_no_expected_slot_rejects_otherwise_well_formed_evidence(self) -> None:
        self.complete_fixture()
        self.assert_blocked(inspect(self.root), "expected_current_redacted_device_label_and_slot_required")

    def test_missing_sixth_preserve_measurement_blocks_five_valid_images(self) -> None:
        self.complete_fixture()
        data = self.read(MEASUREMENTS)
        del data["partitions"]["boot"]
        self.json(MEASUREMENTS, data)
        result = self.run_full()
        self.assert_blocked(result, "missing_or_invalid_full_active_partition_hash")
        self.assert_blocked(result, "invalid_current_measurement_contract")

    def test_prefix_is_not_a_whole_partition_hash(self) -> None:
        self.complete_fixture()
        data = self.read(MEASUREMENTS)
        row = data["partitions"]["product"]
        row["raw_payload_prefix"] = row.pop("raw_logical")
        self.json(MEASUREMENTS, data)
        self.assert_blocked(self.run_full(), "missing_or_invalid_full_active_partition_hash")

    def test_missing_layout_fails_even_with_complete_raw_hashes(self) -> None:
        self.complete_fixture()
        data = self.read(MEASUREMENTS)
        del data["super_layout"]
        self.json(MEASUREMENTS, data)
        self.assert_blocked(self.run_full(), "missing_full_active_reference_super_descriptor")

    def test_bounded_product_recipe_is_not_accepted_as_full_recipe(self) -> None:
        self.complete_fixture()
        recipes = self.read(RECIPE_REGISTRY)
        proto = self.put("recipes/images/product_b/build_product_b.py", b"bounded")
        recipes["recipes"]["product"] = {**proto, "output_kind": "raw_logical_partition_image"}
        self.json(RECIPE_REGISTRY, recipes)
        self.assert_blocked(self.run_full(), "invalid_full_partition_recipe")

    def test_historical_image_hash_cannot_be_declared_as_stock(self) -> None:
        self.complete_fixture()
        lock = self.read(INPUT_LOCK)
        lock["items"][0]["sha256"] = self.read("manifests/images-v365.json")["images"][PARTITIONS[0]]["sha256"]
        self.json(INPUT_LOCK, lock)
        report = self.run_full()
        self.assert_blocked(report, "invalid_partition_dependency_policy")
        self.assertIn("Historical V365 image denied as build input", json.dumps(report))

    def test_bounded_artifact_inventory_has_no_full_success(self) -> None:
        _, _, output, receipt = BOUNDED[0]
        payload = b"not a real image"
        self.put(output, payload)
        expected = identity(payload)
        self.json(receipt, {
            "candidate_sha256": expected["sha256"], "candidate_bytes": expected["bytes"],
            "status": "bounded_recipe_passed_not_v365_release",
        })
        result = inspect(self.root, mode="components")
        self.assertEqual(result["status"], "component_inventory_only")
        self.assertTrue(result["component_artifacts"][0]["available"])
        self.assertTrue(result["component_artifacts"][0]["receipt_size_matches"])
        self.assertFalse(result["component_artifacts"][0]["full_partition_verified"])
        self.assertFalse(result["ready_for_independent_full_build"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
