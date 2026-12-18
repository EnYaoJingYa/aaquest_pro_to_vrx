"""Independently verify a generated metadata record; never read any image payload."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import struct
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
REFERENCE = HERE.parent / "vendor" / "v365_manual_readback_geometry_receipt.json"
PIN = "31cce1fd634e0656c35dd9bab1e941fff44282ada8492f060e99d56c8cbeb9bc"
MAX_JSON_BYTES = 256 * 1024
MAX_RECORD = 65536


def need(cond: bool, reason: str) -> None:
    if not cond:
        raise ValueError(reason)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def reviewed_index_hashes() -> dict[int, dict[str, str]]:
    with REFERENCE.open("rb") as stream:
        data = stream.read(MAX_JSON_BYTES + 1)
    need(len(data) <= MAX_JSON_BYTES and sha(data.replace(b"\r\n", b"\n")) == PIN,
         "Reviewed geometry receipt does not match its pin")
    ref = json.loads(data)
    info = ref["super"]
    need(ref["evidence_type"] == "user_supplied_manual_readback_metadata_geometry_receipt"
         and info["metadata_slots"] == 3 and info["header_and_table_sha256_verified"] is True,
         "Expected geometry from the reviewed offline manual capture")
    rows = info["captured_index_entries"]
    need(len(rows) == 3 and {x["metadata_index"] for x in rows} == {0, 1, 2}
         and all(x["primary_backup_identical"] is True for x in rows), "Not all copy pairs verified")
    return {x["metadata_index"]: {"header_sha256": x["header_sha256_full_bytes"],
                                  "tables_sha256": x["tables_sha256"]} for x in rows}


def payload_hashes(record: bytes) -> dict[str, str]:
    need(256 < len(record) <= MAX_RECORD, "Bad length for metadata record")
    header, tables = record[:256], record[256:]
    need(struct.unpack_from("<IHHI", header) == (0x414C5030, 10, 2, 256)
         and struct.unpack_from("<I", header, 44)[0] == len(tables),
         "Not a complete liblp 10.2 header and table record")
    need(hashlib.sha256(header[:12] + bytes(32) + header[44:]).digest() == header[12:44]
         and hashlib.sha256(tables).digest() == header[48:80], "Internal metadata checksum mismatch")
    return {"header_sha256": sha(header), "tables_sha256": sha(tables)}


def verify(candidate: dict[str, Any], ref: dict[int, dict[str, str]]) -> dict[str, Any]:
    need(candidate["schema"] == 1 and candidate["kind"] == "stock_only_liblp_metadata_record_not_a_flash_image"
         and candidate["partition_payload_read"] is False and candidate["reference_input_read"] is False
         and candidate["whole_super_image_generated"] is False and candidate["release_ready"] is False,
         "Candidate must be from the metadata-only stage, not a physical image")
    metadata = candidate["metadata"]
    s = metadata["record_hex"]
    need(isinstance(s, str) and 512 < len(s) <= 2 * MAX_RECORD and len(s) % 2 == 0
         and re.fullmatch(r"[0-9a-f]+", s) is not None, "Malformed metadata record hex")
    record = bytes.fromhex(s)
    result = payload_hashes(record)
    need(metadata["record_bytes"] == len(record) and metadata["active_record_indices"] == [0, 1]
         and all(metadata[k] == v for k, v in result.items()), "Record receipt does not match the byte content")
    match = {
        "0": result == ref[0],
        "1": result == ref[1],
        "2": metadata["index2_retained_stock"] == ref[2],
    }
    return {
        "schema": 1,
        "scope": "liblp_headers_and_tables_only",
        "status": ("stock_generated_active_metadata_matches_reference" if all(match.values())
                   else "metadata_does_not_match_reference"),
        "generated_active_header_and_tables": result,
        "generated_active_record_bytes": len(record),
        "index0_1_active_record_matches": match["0"] and match["1"],
        "index2_original_stock_hash_matches": match["2"],
        "metadata_matches_by_index": match,
        "metadata_padding_checked": False,
        "partition_or_cow_payload_read": False,
        "whole_super_exact": False,
        "full_scope_match": False,
        "hardware_pass": False,
        "release_ready": False,
    }


def main() -> int:
    try:
        raw = sys.stdin.buffer.read(MAX_JSON_BYTES + 1)
        need(len(raw) <= MAX_JSON_BYTES, "Candidate JSON too large")
        candidate = json.loads(raw.decode("utf-8-sig"))
        result = verify(candidate, reviewed_index_hashes())
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, struct.error) as error:
        print(json.dumps({"status": "metadata_verification_error", "error": str(error),
                          "whole_super_exact": False, "release_ready": False}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["index0_1_active_record_matches"] and result["index2_original_stock_hash_matches"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
