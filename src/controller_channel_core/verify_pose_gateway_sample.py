"""Compare the historical v32 APK with the exact file in manual B base only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src/system_recovery"), str(ROOT / "tests/package_validation")]
from build_stock_ui_subset import B_TABLE_SHA, DONOR_SIZE, ExtentView, load_ext4, sha_stream
from measure_readback_b_base import (
    DEFAULT_RECEIPT, EXPECTED_FILE_BYTES, LIVE_TYPE, READBACK, _choose,
    _fingerprint, _read_json, _regular_path, _slots, inspect_stock_metadata,
)

APK_SUBDIR = ("offline_vrx_controller_pose_gateway_v32_20261217/"
              "candidate.v32-ring-window")
APK_PATH_IN_SYSTEM_EXT = "/app/VrxPoseGatewayV7/PoseGateway.apk"
APK_SHA = "7355d76c25c7eb1a8ab3d4d0c755ad5c9e6d89dfded32b4e2451fab5cdb2f717"
APK_BYTES = 1_213_002
PARSER_SHA = "12d5a1d5f80f1d0948cc58942416749df986c112ecd6eee6cad1cd836595fca7"


def require(condition: bool, message: str) -> None:
    """Use explicit checks so optimized Python cannot skip validation."""
    if not condition:
        raise ValueError(message)


def checked_digest(path: Path, size: int | None = None) -> str:
    """Read one named file and check its identity before and after hashing."""
    before = _fingerprint(path.lstat())
    if size is not None:
        require(before[2] == size, f"Unexpected size: {path.name}")
    with path.open("rb") as stream:
        require(_fingerprint(os.fstat(stream.fileno())) == before, f"Changed: {path.name}")
        value = sha_stream(stream)
        require(_fingerprint(os.fstat(stream.fileno())) == before, f"Changed: {path.name}")
    require(_fingerprint(path.lstat()) == before, f"Changed: {path.name}")
    return value


def historical_identity() -> str:
    """Treat the old APK only as comparison evidence, not a build input."""
    historical_apk = _regular_path(ROOT / 'inputs/dependencies/approved', f"{APK_SUBDIR}/pose-gateway.apk")
    record = _read_json(_regular_path(ROOT / 'reference/local/acceptance', f"{APK_SUBDIR}/build.json"))
    require(record.get("version_code") == 32 and record.get("sha256") == APK_SHA,
            "Missing exact historical v32 APK receipt")
    require(record.get("sources", {}).get("ControllerChannels1154.java") == PARSER_SHA,
            "Restored Java parser is not pinned by the historical receipt")
    source = _regular_path(ROOT, "src/controller_channel_core/ControllerChannels1154.java")
    require(checked_digest(source) == PARSER_SHA, "Restored Java parser source changed")
    result = checked_digest(historical_apk, APK_BYTES)
    require(result == APK_SHA, "Historical APK bytes differ from receipt")
    return result


def readback_identity() -> str:
    """Bound all ext4 reads to the validated system_ext_b backup mapping."""
    ext4 = load_ext4()
    from ext4.inode import File

    evidence = _read_json(DEFAULT_RECEIPT)["live"]
    require(evidence["evidence_type"] == LIVE_TYPE and evidence["active_slot"] == "_b",
            "No independent B partition size receipt")
    sizes = _slots(evidence["partition_size_bytes"], "_b")
    require(sizes["system_ext_b"] == DONOR_SIZE, "Unexpected system_ext_b size")
    source = _regular_path(ROOT, READBACK)
    before = _fingerprint(source.lstat())
    require(before[2] == EXPECTED_FILE_BYTES, "Unexpected manual readback size")
    with source.open("rb", buffering=0) as readback:
        require(_fingerprint(os.fstat(readback.fileno())) == before, "Readback changed before open")
        metadata = inspect_stock_metadata(readback, before[2])
        maps, _ = _choose(metadata, B_TABLE_SHA, sizes)
        view = ExtentView(readback, maps["system_ext_b"], sizes["system_ext_b"])
        inode = ext4.Volume(view).inode_at(APK_PATH_IN_SYSTEM_EXT)
        require(isinstance(inode, File) and inode.i_size == APK_BYTES, "Unknown target APK type or size")
        with inode.open() as content:
            digest = sha_stream(content)
        require(_fingerprint(os.fstat(readback.fileno())) == before, "Readback changed while hashing")
    require(_fingerprint(source.lstat()) == before, "Readback path changed")
    return digest


def main() -> int:
    """Report exact archived identity; never claim reproducibility or execution."""
    try:
        historical_hash = historical_identity()
        current_hash = readback_identity()
        matched = current_hash == historical_hash
        report = {
            "status": "historical_v32_exactly_present_in_manual_b_base" if matched else "hash_mismatch",
            "system_ext_relative_path": APK_PATH_IN_SYSTEM_EXT,
            "apk_bytes": APK_BYTES,
            "receipt_apk_sha256": APK_SHA,
            "historical_apk_sha256": historical_hash,
            "current_manual_apk_sha256": current_hash,
            "historical_receipt_parser_source_sha256": PARSER_SHA,
            "current_b_base_sha256_matches": matched,
            "apk_rebuilt": False,
            "runtime_or_merged_readback_verified": False,
            "readback_used_as_build_input": False,
            "full_system_ext_image_matches": False,
        }
        print(json.dumps(report, indent=2))
        return 0 if matched else 1
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"status": "not_verified", "reason": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
