"""Find the stock-built catalog in one approved service file in the manual B readback.

This is a comparison only. No device, calibration, other system files, A-slot
mapping, merged overlay, provider access, or runtime is inspected.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

from generate_camera_catalog import CATALOG_SHA, CATALOG_SIZE, PROJECT
from build_stock_ui_subset import B_TABLE_SHA, ExtentView, load_ext4, regular, require

SERVICE = "/bin/vrx-meta-camera-service"
SERVICE_LIMIT = 2 * 1024 * 1024
HISTORICAL_SERVICE_SHA = "8abf0168258cff0da1facd7999aa4c595ac9b313a9f0d001d17c932545a55a9e"
SYSTEM_EXT_B_SIZE = 1_357_778_944


def candidate(run_id: str) -> bytes:
    """Read exactly the expected component from a pinned project output path."""
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,44}", run_id) is not None,
            "Invalid catalog run identifier")
    path = (PROJECT / "out/system_recovery/camera_catalog"
            / run_id / "world-tracking-iot-catalog.json")
    with regular(path).open("rb") as stream:
        require(os.fstat(stream.fileno()).st_size == CATALOG_SIZE, "Catalog length mismatch")
        payload = stream.read(CATALOG_SIZE + 1)
    require(len(payload) == CATALOG_SIZE and sha256(payload).hexdigest() == CATALOG_SHA,
            "Catalog SHA-256 mismatch")
    return payload


def verify(run_id: str) -> dict:
    """Read the bounded single regular service through the verified B-base mapping."""
    catalog = candidate(run_id)
    ext4 = load_ext4()
    sys.path.insert(0, str(PROJECT / "tests/package_validation"))
    from measure_readback_b_base import (
        DEFAULT_RECEIPT, EXPECTED_FILE_BYTES, LIVE_TYPE, READBACK, _choose,
        _fingerprint, _read_json, _regular_path, _slots, inspect_stock_metadata,
    )

    path = _regular_path(PROJECT, READBACK)
    anchor = _fingerprint(regular(path).lstat())
    require(anchor[2] == EXPECTED_FILE_BYTES, "Manual reference geometry changed")
    evidence = _read_json(DEFAULT_RECEIPT)["live"]
    require(evidence["active_slot"] == "_b" and evidence["evidence_type"] == LIVE_TYPE,
            "Missing independently approved B-slot evidence")
    sizes = _slots(evidence["partition_size_bytes"], "_b")
    length = sizes["system_ext_b"]
    require(length == SYSTEM_EXT_B_SIZE, "Unexpected B-base SYSTEM_EXT geometry")
    with path.open("rb", buffering=0) as stream:
        require(_fingerprint(os.fstat(stream.fileno())) == anchor, "Manual reference changed on open")
        metadata = inspect_stock_metadata(stream, anchor[2])
        maps, _ = _choose(metadata, B_TABLE_SHA, sizes)
        volume = ext4.Volume(ExtentView(stream, maps["system_ext_b"], length))
        inode = volume.inode_at(SERVICE)
        require(isinstance(inode, ext4.File) and 0 < inode.i_size <= SERVICE_LIMIT,
                "Current service is missing, nonregular, or exceeds the read cap")
        with inode.open("rb") as content:
            raw = content.read(SERVICE_LIMIT + 1)
        require(len(raw) == inode.i_size, "Short or over-cap read of current service")
        require(_fingerprint(os.fstat(stream.fileno())) == anchor, "Manual reference changed on read")
    require(_fingerprint(path.lstat()) == anchor, "Manual reference path changed")
    # Reject duplicates or absence; only an exact occurrence of the full JSON counts.
    occurrences = raw.count(catalog)
    require(occurrences == 1, f"Expected one exact catalog occurrence, found {occurrences}")
    service_sha = sha256(raw).hexdigest()
    return {
        "status": "exact_catalog_matches_single_occurrence_in_current_b_base_service",
        "reference": "manual_readback_system_ext_b_base_not_merged",
        "service_path": SERVICE,
        "service_bytes": len(raw),
        "service_sha256": service_sha,
        "same_service_as_historical_build2": service_sha == HISTORICAL_SERVICE_SHA,
        "catalog_bytes": CATALOG_SIZE,
        "catalog_sha256": CATALOG_SHA,
        "catalog_occurrences": occurrences,
        "matches_entire_partition": False,
        "running_service_verified": False,
        "hardware_access": False,
        "release_ready": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="Existing catalog build run identifier")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.run_id), indent=2, ensure_ascii=True))
    except (OSError, ValueError, KeyError, TypeError, ImportError) as error:
        parser.exit(2, f"Current catalog comparison refused: {error}\n")


if __name__ == "__main__":
    main()
