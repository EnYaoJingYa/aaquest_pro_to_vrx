"""Summarize only pinned, previously validated offline evidence for preflight."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_build_metadata import _identity, _regular_path
from verify_package_images import PARTITIONS, _unique_object

PINS = {
    "geometry": (
        "tests/vendor/v365_manual_readback_geometry_receipt.json",
        "31cce1fd634e0656c35dd9bab1e941fff44282ada8492f060e99d56c8cbeb9bc",
    ),
    "b_base": (
        "tests/package_validation/readback_b_base_receipt.json",
        "f3c801bcf8b3b44b86fe2ee4521ebf95deb401a5963a9096e2676a746c324b00",
    ),
    "a_alias": (
        "tests/package_validation/super_slot_coverage_receipt.json",
        "41bc5508c5cc2bf2d0f7b5e41d742e1a00a9c84fbb21807ea68ae445e58aefe2",
    ),
}
B_LABELS = {f"{name}_b" for name in PARTITIONS}
A_LABELS = {f"{name}_a" for name in PARTITIONS}


def _require(condition: bool, error: str) -> None:
    if not condition:
        raise ValueError(error)


def _pinned_receipt(root: Path, name: str) -> dict[str, Any]:
    relative, pin = PINS[name]
    path = _regular_path(root, relative)
    # All pinned inputs are short JSON receipts, not images or device files.
    _require(path.stat().st_size <= 512 * 1024, "Receipt exceeds the metadata size limit")
    with path.open("rb") as stream:
        data = stream.read(512 * 1024 + 1)
    _require(len(data) <= 512 * 1024, "Receipt exceeds the metadata read limit")
    data = data.replace(b"\r\n", b"\n")
    _require(hashlib.sha256(data).hexdigest() == pin, "Receipt fingerprint differs from the reviewed revision")
    doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    _require(isinstance(doc, dict), "Receipt object expected")
    return doc


def _geometry(doc: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    _require(doc["evidence_type"] == "user_supplied_manual_readback_metadata_geometry_receipt",
             "Not the reviewed manual-readback geometry receipt")
    slots, sup, gpt = doc["slot_association"], doc["super"], doc["gpt"]
    _require(slots["independently_reported_active_slot"] == "_b"
             and slots["slot_inferred_from_metadata_index"] is False
             and slots["current_runtime_snapshot_status"] == "not_observed",
             "Expected external B association and unknown snapshot state")
    _require(sup["header_and_table_sha256_verified"] is True
             and doc["source"]["source_file_stamps_unchanged_during_recheck"] is True,
             "Verified super metadata not recorded")
    _require(gpt["user_identity_calibration_data_and_key_rows_omitted"] is True
             and all(lun["primary_backup_headers_and_entry_array_crc32_checked"] is True
                     for lun in gpt["luns"]), "Expected verified, redacted GPT geometry")
    indices = {row["metadata_index"]: row for row in sup["captured_index_entries"]}
    _require(set(indices) == {0, 1, 2} and all(row["primary_backup_identical"] is True for row in indices.values())
             and indices[0]["tables_sha256"] == indices[1]["tables_sha256"]
             and indices[1]["tables_sha256"] != indices[2]["tables_sha256"]
             and set(slots["independently_reported_partition_sizes_bytes"]) == B_LABELS,
             "Unexpected verified metadata index or scope relationship")
    geometry = {
        "status": "verified_offline_gpt_and_super_metadata_only",
        "gpt_lun_indices_with_primary_backup_checks": sorted(lun["lun_index"] for lun in gpt["luns"]),
        "gpt_allowlisted_labels": gpt["allowlisted_label_count"],
        "gpt_allowlisted_geometry_changed_from_comparison": gpt["compared_geometry_changed"],
        "physical_super_bytes": sup["image_bytes"],
        "super_logical_block_bytes": sup["logical_block_bytes"],
        "verified_metadata_indices": sorted(indices),
        "b_matching_metadata_indices": [0, 1],
        "b_tables_sha256": indices[1]["tables_sha256"],
        "a_shaped_index2_tables_sha256": indices[2]["tables_sha256"],
        "recorded_cow_allocation_bytes": sup["b_layout_summary"]["recorded_cow_allocated_bytes"],
        "physical_payloads_verified": False,
    }
    return geometry, slots["independently_reported_partition_sizes_bytes"]


def _b_base(doc: dict[str, Any], geometry: dict[str, Any], sizes: dict[str, Any]) -> dict[str, Any]:
    _require(doc["evidence_type"] == "manual_readback_regular_b_base_logical_hashes_not_merged_runtime"
             and doc["independent_fastbootd_slot"] == "_b"
             and doc["metadata_index"] == 1
             and doc["approved_metadata_tables_sha256"] == geometry["b_tables_sha256"]
             and doc["source_bytes"] == geometry["physical_super_bytes"]
             and doc["base_hashes_complete_for_five_only"] is True
             and doc["covers_full_system_scope"] is False
             and doc["current_running_payload_verified"] is False
             and doc["snapshot_merge_verified"] is False
             and set(doc["partitions"]) == B_LABELS, "B base receipt is not bound to the reviewed geometry")
    rows = {}
    for name, record in doc["partitions"].items():
        digest, length = _identity({"sha256": record["base_sha256"], "bytes": record["logical_bytes"]})
        _require(length == sizes[name], f"{name}: B base and independently observed sizes differ")
        rows[name] = {"logical_bytes": length, "base_sha256": digest,
                      "same_name_cow_present_not_read": record["same_name_cow_present_but_not_read"]}
    return {
        "status": "verified_five_b_base_hashes_from_offline_readback",
        "partitions": rows,
        "total_logical_bytes": sum(row["logical_bytes"] for row in rows.values()),
        "measured_partition_count": len(rows),
        "active_runtime_payload_verified": False,
        "full_system_scope_verified": False,
    }


def _a_alias(doc: dict[str, Any], geometry: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    slots = doc["slot_dimension"]
    _require(doc["evidence_type"] == "offline_slot_and_payload_role_coverage_matrix"
             and slots["a_shaped_metadata_index"] == 2
             and slots["a_shaped_metadata_tables_sha256"] == geometry["a_shaped_index2_tables_sha256"]
             and slots["b_metadata_tables_sha256"] == geometry["b_tables_sha256"]
             and doc["full_release_verified"] is False
             and doc["payload_role_dimension"]["regular_a_base"]["payload_read"] is False
             and set(slots["a_regular_partitions"]) == A_LABELS
             and set(slots["b_regular_partitions"]) == B_LABELS, "Untrusted or incompatible A/B matrix")
    for name, row in slots["b_regular_partitions"].items():
        _require(row["base_sha256"] == base["partitions"][name]["base_sha256"], "A/B matrix B digest differs")
    result = {}
    for name, row in slots["a_regular_partitions"].items():
        count, alias = row["logical_bytes_in_index_2"], row["physical_bytes_aliased_across_tables"]
        _require(type(count) is int and type(alias) is int and count > 0 and 0 <= alias <= count
                 and row["independent_a_payload_verified"] is False,
                 f"{name}: invalid alias measurement or receipt claims A payload proof")
        result[name] = {"described_bytes": count, "aliased_bytes": alias}
    return {
        "status": "verified_cross_table_alias_metadata_not_independent_a_payload",
        "a_shaped_metadata_index": 2,
        "partitions": result,
        "described_total_bytes": sum(row["described_bytes"] for row in result.values()),
        "aliased_total_bytes": sum(row["aliased_bytes"] for row in result.values()),
        "independent_a_payload_verified": False,
        "a_payload_read_by_preflight": False,
    }


def summarize(root: Path) -> dict[str, Any]:
    """Keep useful offline evidence independent of the full-active acceptance gate."""
    result: dict[str, Any] = {
        "coverage": "reviewed_offline_receipts_not_full_active_scope",
        "geometry": {"status": "reviewed_receipt_unavailable_or_invalid"},
        "b_base": {"status": "reviewed_receipt_unavailable_or_invalid", "measured_partition_count": 0},
        "a_alias": {"status": "reviewed_receipt_unavailable_or_invalid"},
        "runtime_overlay": {"status": "not_observed", "snapshot_merge_verified": False, "cow_payload_read": False},
        "raw_dump_read_by_preflight": False,
        "warnings": [],
    }
    try:
        result["geometry"], observed_sizes = _geometry(_pinned_receipt(root, "geometry"))
        result["runtime_overlay"]["recorded_cow_allocation_bytes_geometry_only"] = (
            result["geometry"]["recorded_cow_allocation_bytes"]
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        result["warnings"].append(f"geometry_receipt_not_accepted: {exc}")
        return result
    try:
        result["b_base"] = _b_base(_pinned_receipt(root, "b_base"), result["geometry"], observed_sizes)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        result["warnings"].append(f"b_base_receipt_not_accepted: {exc}")
        return result
    try:
        result["a_alias"] = _a_alias(_pinned_receipt(root, "a_alias"), result["geometry"], result["b_base"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        result["warnings"].append(f"a_alias_receipt_not_accepted: {exc}")
    return result
