"""Inspect offline evidence and prerequisites. Never build, flash, or publish."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "package_validation"))

from active_slot_coverage import REQUIRED_SYSTEM_FLOOR, validate_inventory
from preflight_readback_evidence import summarize as summarize_offline_readback
from verify_active_slot import EVIDENCE_TYPE, _read_json, load_reference
from verify_build_metadata import ORIGINAL_ROOTS, SOURCE_EXTENSIONS, SOURCE_ROOTS, _identity, _path_map, _regular_path, _relative
from verify_package_images import _hash_file

RECIPE_REGISTRY = "manifests/full-build-recipes.json"
DEPS = "manifests/dependencies-v365.json"
INPUT_LOCK = "manifests/local-inputs.lock.json"
INVENTORY = "out/reference/scope.json"
MEASUREMENTS = "out/reference/active-slot.json"

BOUNDED = (
    ("product", "bounded_partition_candidate",
     "out/product/no_reference_harness/project/out/product/build001/product.candidate.img",
     "out/product/no_reference_harness/project/out/product/build001/result.json"),
    ("system_ext", "controller_component_elf",
     "out/system_ext/controller-local-exact/vrx-controller-scaffold", None),
    ("system_ext", "camera_object_only", "out/system_ext/vrx_gpu_yuv_copy.o", None),
    ("odm", "head_helper_component_elf", "out/odm/ndk-r27d-01/vrx-controller-head-helper",
     "out/odm/ndk-r27d-01/verification.json"),
    ("odm", "clock_provider_component_elf", "out/odm/clocks/vrx-clocks-hal",
     "out/odm/clocks/verification.json"),
    ("odm", "controller_session_component_elf", "out/odm/controller-session-local/vrx-controller-session",
     "out/odm/controller-session-local/verification.json"),
)


def _issue(issues: list[dict[str, Any]], code: str, **details: Any) -> None:
    issues.append({"code": code, **details})


def _json(root: Path, name: str) -> Any:
    """Read a regular project-local JSON file without following linked parents."""
    return _read_json(_regular_path(root, name))


def _optional_document(root: Path, path: str, issues: list[dict[str, Any]], code: str) -> Any:
    try:
        document = _json(root, path)
        if not isinstance(document, dict):
            raise ValueError("Document must be a JSON object")
        return document
    except (OSError, ValueError, TypeError) as exc:
        _issue(issues, code, path=path, reason=str(exc))
        return None


def _bounded_inventory(root: Path) -> list[dict[str, Any]]:
    """Inventory known bounded artifacts by metadata; never promote them to complete images."""
    result = []
    for name, kind, relative, receipt_path in BOUNDED:
        row: dict[str, Any] = {
            "partition": name,
            "kind": kind,
            "path": relative,
            "available": False,
            "full_partition_verified": False,
            "artifact_hash_recomputed_by_preflight": False,
        }
        try:
            path = _regular_path(root, relative)
            row.update(available=True, bytes=path.stat().st_size)
            if receipt_path:
                receipt = _json(root, receipt_path)
                if not isinstance(receipt, dict):
                    raise ValueError("Unexpected receipt")
                recorded_size = receipt.get("candidate_bytes" if name == "product" else "bytes")
                recorded_hash = receipt.get("candidate_sha256" if name == "product" else "sha256")
                _identity({"bytes": recorded_size, "sha256": recorded_hash})
                row["receipt_recorded_sha256"] = recorded_hash
                row["receipt_status"] = receipt.get("status")
                row["receipt_size_matches"] = recorded_size == row["bytes"]
                if "device_run" in receipt:
                    row["receipt_reports_device_run"] = receipt["device_run"] is True
        except (OSError, ValueError, TypeError) as exc:
            row["note"] = str(exc)
        result.append(row)
    return result


def _read_recipes(
    root: Path, required: set[str], issues: list[dict[str, Any]]
) -> dict[str, tuple[str, tuple[str, int]]]:
    registry = _optional_document(root, RECIPE_REGISTRY, issues, "missing_or_invalid_full_recipe_registry")
    rows: dict[str, Any] = {}
    if registry is not None:
        if (not isinstance(registry, dict)
                or set(registry) != {"schema", "target", "recipes"}
                or type(registry["schema"]) is not int or registry["schema"] != 1
                or registry["target"] != "V365" or not isinstance(registry["recipes"], dict)):
            _issue(issues, "invalid_full_recipe_registry_schema", path=RECIPE_REGISTRY)
        else:
            rows = registry["recipes"]
            for extra in sorted(set(rows) - required):
                _issue(issues, "recipe_outside_reconstruct_scope", partition=extra)
    checked: dict[str, tuple[str, tuple[str, int]]] = {}
    for name in sorted(required):
        if name not in rows:
            _issue(issues, "missing_full_partition_recipe", partition=name)
            continue
        try:
            row = rows[name]
            if (not isinstance(row, dict)
                    or set(row) != {"path", "sha256", "bytes", "output_kind"}
                    or row["output_kind"] != "raw_logical_partition_image"):
                raise ValueError("Recipe must declare a full logical image")
            relative = _relative(row["path"])
            if (not relative.startswith(f"recipes/images/{name}/")
                    or Path(relative).suffix.lower() not in {".py", ".ps1", ".sh"}
                    or relative == "recipes/images/product_b/build_product_b.py"):
                raise ValueError("Not a reviewed full-partition recipe path; bounded prototype excluded")
            identity = _identity(row)
            digest, length, stable = _hash_file(_regular_path(root, relative))
            if not stable or (digest, length) != identity:
                raise ValueError("Recipe fingerprint mismatch")
            checked[name] = (relative, identity)
        except (OSError, ValueError, TypeError) as exc:
            _issue(issues, "invalid_full_partition_recipe", partition=name, reason=str(exc))
    return checked


def _read_dependencies(
    root: Path,
    required: set[str],
    recipes: dict[str, tuple[str, tuple[str, int]]],
    issues: list[dict[str, Any]],
) -> None:
    doc = _optional_document(root, DEPS, issues, "missing_or_invalid_production_dependencies")
    lock = _optional_document(root, INPUT_LOCK, issues, "missing_or_invalid_local_input_lock")
    if doc is None:
        for name in sorted(required):
            _issue(issues, "missing_partition_dependency_policy", partition=name)
        return
    if lock is None:
        return
    try:
        if (not isinstance(doc, dict) or set(doc) != {"schema", "target", "images", "source_files"}
                or type(doc["schema"]) is not int or doc["schema"] != 1 or doc["target"] != "V365"
                or not isinstance(doc["images"], dict)):
            raise ValueError("Unexpected production dependency policy schema")
        if (not isinstance(lock, dict) or type(lock.get("schema")) is not int
                or lock["schema"] != 1 or lock.get("target") != "V365"):
            raise ValueError("Unexpected input lock schema")
        sources = _path_map(doc["source_files"], {"path", "bytes", "sha256"})
        pinned = _path_map(lock.get("items"), {"path", "bytes", "sha256", "kind"})
        historical = _json(root, "manifests/images-v365.json")
        if not isinstance(historical, dict) or not isinstance(historical.get("images"), dict):
            raise ValueError("Missing historical fingerprints for input rejection")
        denied_hashes = {
            _identity({"sha256": row["sha256"], "bytes": row["size_bytes"]})[0]
            for row in historical["images"].values()
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        _issue(issues, "invalid_dependency_policy_schema", reason=str(exc))
        return
    for extra in sorted(set(doc["images"]) - required):
        _issue(issues, "dependency_policy_outside_reconstruct_scope", partition=extra)
    for name in sorted(required):
        row = doc["images"].get(name)
        if row is None:
            _issue(issues, "missing_partition_dependency_policy", partition=name)
            continue
        try:
            if (not isinstance(row, dict) or not {"originals", "sources", "tools"} <= set(row)
                    or not set(row) <= {"originals", "sources", "tools", "support"}):
                raise ValueError("Missing originals, sources or tools")
            used: dict[str, tuple[str, int]] = {}
            aliases: set[str] = set()
            for role, names in row.items():
                if not isinstance(names, list) or not names:
                    raise ValueError(f"Empty {role}")
                for value in names:
                    path = _relative(value)
                    if path.casefold() in aliases:
                        raise ValueError(f"Duplicated dependency: {path}")
                    aliases.add(path.casefold())
                    record = (sources if role == "sources" else pinned).get(path)
                    if record is None:
                        raise ValueError(f"Not pinned: {path}")
                    kind = record.get("kind")
                    if role == "sources":
                        if not path.startswith(SOURCE_ROOTS) or Path(path).suffix.lower() not in SOURCE_EXTENSIONS:
                            raise ValueError(f"Not project source: {path}")
                    elif role == "originals":
                        prefix = ORIGINAL_ROOTS.get(kind) if isinstance(kind, str) else None
                        if not prefix or not path.startswith(prefix) or not path.endswith(".img"):
                            raise ValueError(f"Not a pinned stock image: {path}")
                    elif role == "tools":
                        if kind != "offline_tool" or not path.startswith("toolchain/local/"):
                            raise ValueError(f"Not a project-local offline tool: {path}")
                    elif kind != "offline_link_input" or not path.startswith(("inputs/dependencies/", "toolchain/local/")):
                        raise ValueError(f"Not an allowed offline link input: {path}")
                    identity = _identity(record)
                    if identity[0] in denied_hashes:
                        raise ValueError(f"Historical V365 image denied as build input: {path}")
                    file = _regular_path(root, path)
                    if file.stat().st_size != identity[1]:
                        raise ValueError(f"Local pinned file size mismatch: {path}")
                    if role == "sources":
                        digest, length, stable = _hash_file(file)
                        if not stable or (digest, length) != identity:
                            raise ValueError(f"Source content mismatch: {path}")
                    used[path] = identity
            if name in recipes:
                path, identity = recipes[name]
                if path not in row["sources"] or used.get(path) != identity:
                    raise ValueError("Full recipe entrypoint missing from the pinned source closure")
        except (OSError, ValueError, TypeError) as exc:
            _issue(issues, "invalid_partition_dependency_policy", partition=name, reason=str(exc))


def inspect(
    root: Path,
    *,
    mode: str = "full",
    device_label: str | None = None,
    slot: str | None = None,
) -> dict[str, Any]:
    """Report readiness for an independent build; never claim a built release."""
    if mode not in ("full", "components"):
        raise ValueError("Unknown preflight mode")
    root = root.resolve()
    issues: list[dict[str, Any]] = []
    report: dict[str, Any] = {
        "schema": 1,
        "target": "V365",
        "mode": mode,
        "preflight_only": True,
        "status": "component_inventory_only",
        "ready_for_independent_full_build": False,
        "component_artifacts": _bounded_inventory(root),
        "verified_full_partition_outputs": [],
        "full_build_performed": False,
        "release_created": False,
        "active_device_accessed": False,
        "stock_input_hashes_recomputed": False,
        "current_measurement_contract_valid": False,
        "offline_manual_readback": summarize_offline_readback(root),
        "full_active_reference_required": {
            "inventory": INVENTORY,
            "current_measurements": MEASUREMENTS,
            "measured_active_runtime_scope": "complete_independently_declared_system_scope",
            "reviewed_offline_receipts_substitute_for_full_active_reference": False,
        },
        "issues": issues,
    }
    if mode == "components":
        return report

    inventory_doc = _optional_document(root, INVENTORY, issues, "missing_or_invalid_current_scope")
    inventory = None
    if inventory_doc is not None:
        try:
            inventory = validate_inventory(inventory_doc)
        except (ValueError, TypeError) as exc:
            _issue(issues, "invalid_current_scope_inventory", path=INVENTORY, reason=str(exc))
    covered = set(inventory) if inventory is not None else REQUIRED_SYSTEM_FLOOR
    required = {name for name in covered if inventory is None or inventory[name]["role"] == "reconstruct"}
    report["scope_is_independently_declared"] = inventory is not None
    report["checked_reconstruct_partitions"] = sorted(required)

    reference = _optional_document(root, MEASUREMENTS, issues, "missing_or_invalid_full_active_measurements")
    if not device_label or not slot:
        _issue(issues, "expected_current_redacted_device_label_and_slot_required")
    if not isinstance(reference, dict) or reference.get("evidence_type") != EVIDENCE_TYPE:
        _issue(issues, "full_active_slot_measurement_unavailable", path=MEASUREMENTS,
               offline_b_base_status=report["offline_manual_readback"]["b_base"]["status"])
        reference = {}
    if not isinstance(reference.get("super_layout"), dict):
        _issue(issues, "missing_full_active_reference_super_descriptor", path=MEASUREMENTS,
               offline_super_geometry_status=report["offline_manual_readback"]["geometry"]["status"])
    measured = reference.get("partitions")
    for name in sorted(covered):
        row = measured.get(name) if isinstance(measured, dict) else None
        try:
            if not isinstance(row, dict):
                raise ValueError("No partition measurement")
            _, length = _identity(row.get("raw_logical"))
            if type(row.get("logical_size_bytes")) is not int or length != row["logical_size_bytes"]:
                raise ValueError("Missing full logical byte length or not fully measured")
        except (ValueError, TypeError) as exc:
            offline_rows = report["offline_manual_readback"]["b_base"].get("partitions", {})
            _issue(issues, "missing_or_invalid_full_active_partition_hash", partition=name, reason=str(exc),
                   offline_base_hash_available=f"{name}_b" in offline_rows)
    if reference and inventory is not None and device_label and slot:
        try:
            load_reference(_regular_path(root, MEASUREMENTS), device_label, slot, "raw_logical", inventory)
            report["current_measurement_contract_valid"] = True
        except (OSError, ValueError, TypeError) as exc:
            _issue(issues, "invalid_current_measurement_contract", reason=str(exc))
    recipes = _read_recipes(root, required, issues)
    _read_dependencies(root, required, recipes, issues)
    report["ready_for_independent_full_build"] = not issues
    report["status"] = "preflight_ready_only" if not issues else "full_preflight_blocked"
    return report


def main(argv: list[str] | None = None) -> int:
    """Run the offline preflight. Zero is inspection/readiness, not completion."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("full", "components"), nargs="?", default="full")
    parser.add_argument("--device-label", help="Independently confirmed stable, redacted device label")
    parser.add_argument("--slot", choices=("_a", "_b"), help="Independently confirmed active slot")
    args = parser.parse_args(argv)
    report = inspect(ROOT, mode=args.mode, device_label=args.device_label, slot=args.slot)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if args.mode == "components" or report["ready_for_independent_full_build"] else 1


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
