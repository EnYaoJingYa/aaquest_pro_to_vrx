"""Build a two-axis offline slot/role coverage matrix from reviewed receipts."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_active_slot import _read_json
from verify_build_metadata import _identity, _regular_path
from verify_package_images import PARTITIONS, _hash_file
from verify_slot_sizes import DEFAULT_PRODUCT

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GEOMETRY_PATH = "tests/vendor/v365_manual_readback_geometry_receipt.json"
GEOMETRY_LF_SHA = "31cce1fd634e0656c35dd9bab1e941fff44282ada8492f060e99d56c8cbeb9bc"
BASE_PATH = "tests/package_validation/readback_b_base_receipt.json"
BASE_TYPE = "manual_readback_regular_b_base_logical_hashes_not_merged_runtime"
A_KEYS = {f"{name}_a" for name in PARTITIONS}
B_KEYS = {f"{name}_b" for name in PARTITIONS}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _range_data(
    layout: dict[str, Any], lower: int, upper: int, block: int
) -> tuple[dict[str, dict[str, Any]], list[tuple[int, int, str]]]:
    """Return validated LINEAR half-open ranges; ZERO has no physical interval."""
    backing = layout["backing_devices"]
    _require(len(backing) == 1 and backing[0]["name"] == "super" and backing[0]["bytes"] == upper,
             "Unexpected backing device")
    rows: dict[str, dict[str, Any]] = {}
    spans: list[tuple[int, int, str]] = []
    for row in layout["logical_partitions"]:
        name = row["name"]
        _require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+", name) is not None
                 and name not in rows, "Invalid or duplicated partition label")
        rows[name] = row
        covered = 0
        for item in row["extents"]:
            size = item["bytes"]
            _require(type(size) is int and size > 0 and size % block == 0
                     and item["logical_offset_bytes"] == covered, f"Invalid logical span for {name}")
            covered += size
            if item["type"] == "linear":
                start = item["physical_offset_bytes"]
                _require(type(start) is int and item["backing_device"] == "super" and start % block == 0
                         and lower <= start < start + size <= upper, f"Invalid linear span for {name}")
                spans.append((start, start + size, name))
            else:
                _require(item["type"] == "zero", f"Unsupported span type for {name}")
        _require(type(row["bytes"]) is int and covered == row["bytes"], f"Invalid logical coverage for {name}")
    spans.sort()
    stop = lower
    for start, finish, name in spans:
        _require(start >= stop, f"Overlapping physical ranges within one table for {name}")
        stop = finish
    return rows, spans


def compare_ranges(
    a: dict[str, Any], b: dict[str, Any], lower: int, upper: int, block: int,
    a_labels: set[str] = A_KEYS, b_labels: set[str] = B_KEYS,
) -> dict[str, Any]:
    """Compare mappings, never contents; aliasing is not independence."""
    _require(type(block) is int and block > 0 and 0 <= lower < upper, "Invalid bounds")
    a_rows, a_spans = _range_data(a, lower, upper, block)
    b_rows, b_spans = _range_data(b, lower, upper, block)
    _require(a_labels <= set(a_rows) and b_labels <= set(b_rows), "Required A/B logical rows absent")
    result = {}
    for name in sorted(a_labels):
        row = a_rows[name]
        linear = 0
        aliases: dict[str, int] = {}
        for start, finish, owner in a_spans:
            if owner != name:
                continue
            linear += finish - start
            for b_start, b_finish, b_owner in b_spans:
                intersection = min(finish, b_finish) - max(start, b_start)
                if intersection > 0:
                    aliases[b_owner] = aliases.get(b_owner, 0) + intersection
        shared = sum(aliases.values())
        _require(shared <= linear, "Overlapping intersection arithmetic")
        result[name] = {
            "logical_bytes_in_index_2": row["bytes"],
            "linear_bytes": linear,
            "zero_extent_bytes": row["bytes"] - linear,
            "physical_bytes_aliased_across_tables": shared,
            "physical_bytes_not_aliased_in_b_table": linear - shared,
            "overlap_with_b_table_bytes_by_mapping": aliases,
            "payload_status": "not_read_aliased_metadata" if shared else "not_read_no_alias_found_metadata_only",
            "independent_a_payload_verified": False,
        }
    return result


def _file_identity(value: str, size: int) -> tuple[str, int]:
    return _identity({"sha256": value, "bytes": size})


def product_compare(base: dict[str, Any], candidate: tuple[str, int], built: dict[str, Any]) -> dict[str, Any]:
    """Cross-check a clean bounded build receipt and prior B-base measurement with current candidate bytes."""
    base_id = _file_identity(base["base_sha256"], base["logical_bytes"])
    recorded = _file_identity(built["candidate_sha256"], built["candidate_bytes"])
    prior = _file_identity(base["candidate_sha256"], base["candidate_bytes"])
    same_size, same_hash = candidate[1] == base_id[1], candidate[0] == base_id[0]
    _require(candidate == recorded == prior, "Clean build, current candidate and prior independent capture disagree")
    _require(built["status"] == "bounded_recipe_passed_not_v365_release"
             and built["reference_compared"] is False and built["deployable"] is False,
             "Unexpected status in bounded clean build receipt")
    _require(base.get("candidate_matches_base_bytes") is (same_size and same_hash),
             "Candidate comparison inconsistent with prior measurement")
    return {
        "role": "bounded_image_candidate",
        "bytes": candidate[1],
        "sha256": candidate[0],
        "matches_clean_build_and_prior_candidate_receipts": True,
        "matches_readback_b_base_size": same_size,
        "matches_readback_b_base_sha256": same_hash,
        "full_partition_release_verified": False,
        "current_runtime_payload_verified": False,
    }


def inspect() -> dict[str, Any]:
    """No raw Super/A/COW access; use only the verified metadata and B receipt."""
    geometry_path = _regular_path(ROOT, GEOMETRY_PATH)
    saved_geometry = geometry_path.read_bytes()
    normalized_geometry = saved_geometry.replace(b"\r\n", b"\n")
    _require(hashlib.sha256(normalized_geometry).hexdigest() == GEOMETRY_LF_SHA,
             "Reviewed geometry receipt fingerprint changed")
    geometry = _read_json(geometry_path)
    _require(json.loads(saved_geometry.decode("utf-8-sig")) == geometry
             and geometry["evidence_type"] == "user_supplied_manual_readback_metadata_geometry_receipt",
             "Expected independently reviewed geometry receipt")
    super_info = geometry["super"]
    _require(super_info["header_and_table_sha256_verified"] is True, "Unverified metadata table")
    slots = geometry["slot_association"]
    _require(slots["independently_reported_active_slot"] == "_b"
             and slots["slot_inferred_from_metadata_index"] is False, "Active slot not independently corroborated")
    index = {row["metadata_index"]: row for row in super_info["captured_index_entries"]}
    _require(set(index) == {0, 1, 2} and all(row["primary_backup_identical"] is True for row in index.values()),
             "Expected three verified index pairs")
    b_id, a_id = index[1]["tables_sha256"], index[2]["tables_sha256"]
    _require(index[0]["tables_sha256"] == b_id and a_id != b_id, "Unexpected table relationship")
    layouts = super_info["layout_tables_by_sha256"]
    b, a = layouts[b_id], layouts[a_id]
    upper = super_info["image_bytes"]
    lower = b["backing_devices"][0]["first_logical_sector"] * super_info["aosp_extent_sector_bytes"]
    _require(a["backing_devices"][0]["first_logical_sector"] == b["backing_devices"][0]["first_logical_sector"],
             "First allocatable logical sector does not agree between tables")
    a_matrix = compare_ranges(a, b, lower, upper, super_info["logical_block_bytes"])
    base = _read_json(_regular_path(ROOT, BASE_PATH))
    _require(base["evidence_type"] == BASE_TYPE and base["independent_fastbootd_slot"] == "_b"
             and base["approved_metadata_tables_sha256"] == b_id and base["source_bytes"] == upper
             and base["base_hashes_complete_for_five_only"] is True
             and base["current_running_payload_verified"] is False and set(base["partitions"]) == B_KEYS,
             "B base receipt does not share the independently verified geometry")
    by_label = {row["name"]: row for row in b["logical_partitions"]}
    b_matrix = {}
    for label in sorted(B_KEYS):
        sample = base["partitions"][label]
        identity = _file_identity(sample["base_sha256"], sample["logical_bytes"])
        _require(identity[1] == by_label[label]["bytes"] == slots["independently_reported_partition_sizes_bytes"][label],
                 f"{label}: B base/metadata/independent sizes differ")
        b_matrix[label] = {
            "logical_bytes": identity[1], "base_sha256": identity[0],
            "payload_status": "independent_manual_readback_regular_base_hashed",
            "same_name_cow_present_not_read": sample["same_name_cow_present_but_not_read"],
            "candidate_status": sample["candidate_status"],
            "candidate_matches_base_bytes": sample["candidate_matches_base_bytes"],
            "merged_runtime_verified": False,
        }
    bounded = _regular_path(ROOT, DEFAULT_PRODUCT)
    digest, size, stable = _hash_file(bounded)
    _require(stable, "Product candidate changed while rehashing")
    build_path = str(Path(DEFAULT_PRODUCT).with_name("result.json")).replace("\\", "/")
    verified_product = product_compare(base["partitions"]["product_b"], (digest, size),
                                       _read_json(_regular_path(ROOT, build_path)))
    return {
        "schema": 1,
        "evidence_type": "offline_slot_and_payload_role_coverage_matrix",
        "geometry_receipt_sha256": hashlib.sha256(saved_geometry).hexdigest(),
        "geometry_receipt_lf_sha256": GEOMETRY_LF_SHA,
        "slot_dimension": {
            "independently_reported_active_slot": "_b",
            "a_shaped_metadata_index": 2, "a_shaped_metadata_tables_sha256": a_id,
            "b_geometry_matching_indices": [0, 1], "b_metadata_tables_sha256": b_id,
            "a_regular_partitions": a_matrix, "b_regular_partitions": b_matrix,
        },
        "payload_role_dimension": {
            "physical_super_container": {
                "captured_file_bytes": upper, "structure_only_reused_here": True,
                "complete_physical_container_compared": False, "whole_super_payload_hashed": False,
            },
            "regular_a_base": {"alias_analysis": "metadata_only", "payload_read": False, "integrity_verified": False},
            "regular_b_base": {"readback_five_payload_digests_in_prior_receipt": True, "all_system_partitions": False},
            "runtime_cow_overlay": {
                "recorded_allocation_metadata_only": base["allocated_cow_names_excluded"],
                "payload_read": False, "merge_state_verified": False,
            },
            "reconstructed_product_image_candidate": verified_product,
            "direct_system_partitions": {
                "allowlisted_gpt_structure_only": True, "physical_payloads_verified_by_this_matrix": False,
            },
            "private_or_device_specific": {
                "excluded": ["identity", "keys", "calibration", "user_data"],
                "payload_read": False,
            },
        },
        "full_release_verified": False,
    }


def main() -> int:
    try:
        matrix = inspect()
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        print(json.dumps({"status": "matrix_rejected", "error": str(exc)}))
        return 1
    print(json.dumps(matrix, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
