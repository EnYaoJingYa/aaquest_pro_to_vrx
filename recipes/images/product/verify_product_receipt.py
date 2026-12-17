"""Compare a PRODUCT file-tree snapshot to an independent sanitized receipt.

Only two supplied JSON files are read. No product image or device is accessed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import unicodedata
from typing import Any

SCHEMA_VERSION = 1
MAX_JSON_BYTES = 2 * 1024 * 1024
FULL_HASH = re.compile(r"[0-9a-fA-F]{64}\Z")
HASH_PREFIX = re.compile(r"[0-9a-fA-F]{8,63}\Z")
ORIGIN_LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}\Z")
FILESYSTEM_TYPES = frozenset({1, 2, 4, 6, 8, 10, 12})
EXIT_MATCHED = 0
EXIT_MISMATCH = 1
EXIT_INCOMPLETE = 2
EXIT_INVALID = 3


class EvidenceError(ValueError):
    """The supplied JSON is missing, malformed, or not valid evidence."""


def require(condition: bool, message: str) -> None:
    """Reject malformed evidence before evaluating any comparison."""
    if not condition:
        raise EvidenceError(message)


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys rather than silently applying last-write wins."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def reject_constant(_value: str) -> None:
    """Reject non-JSON numeric constants such as NaN and Infinity."""
    raise EvidenceError("Non-JSON numeric constant")


def load_json(path: Path) -> tuple[dict[str, Any], str]:
    """Read a bounded local regular JSON file and hash the exact evidence bytes."""
    require(path.suffix.lower() == ".json", "Evidence path must end in .json")
    raw_path = str(path.absolute())
    require(not raw_path.startswith(("\\\\", "//", "\\\\?\\", "\\\\.\\")), "Evidence must be local")
    absolute = path.absolute()
    try:
        # Check parents first, so a reparse point is never followed to open a file.
        for item in [*reversed(absolute.parents), absolute]:
            info = item.lstat()
            require(not stat.S_ISLNK(info.st_mode), "Symbolic-link evidence is not allowed")
            require(not (getattr(info, "st_file_attributes", 0) & 0x400), "Reparse-point evidence is not allowed")
        require(stat.S_ISREG(info.st_mode), "Evidence must be a regular file")
        require(info.st_size <= MAX_JSON_BYTES, "Evidence exceeds the JSON size limit")
        with absolute.open("rb") as stream:
            data = stream.read(MAX_JSON_BYTES + 1)
    except FileNotFoundError as exc:
        raise EvidenceError("Evidence file is missing") from exc
    except OSError as exc:
        raise EvidenceError("Evidence file could not be read") from exc
    require(len(data) <= MAX_JSON_BYTES, "Evidence exceeds the JSON size limit")
    try:
        payload = json.loads(
            data.decode("utf-8-sig"),
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
        )
    except EvidenceError:
        raise
    except (ValueError, RecursionError) as exc:
        raise EvidenceError("Evidence is not bounded UTF-8 JSON") from exc
    require(isinstance(payload, dict), "Evidence root must be a JSON object")
    return payload, hashlib.sha256(data).hexdigest()


def valid_file_path(path: str) -> bool:
    """Accept canonical, partition-relative POSIX paths, not OS file paths."""
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 4096 or "\\" in path:
        return False
    if any(unicodedata.category(char).startswith("C") for char in path):
        return False
    return all(part not in {"", ".", ".."} for part in path[1:].split("/"))


def regular_files(snapshot: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract validated regular-file hashes from an existing build snapshot."""
    entries = snapshot.get("entries")
    require(isinstance(entries, dict) and bool(entries), "Candidate snapshot lacks entries")
    require(type(snapshot.get("entry_count")) is int and snapshot["entry_count"] == len(entries),
            "Candidate snapshot entry count mismatch")
    require(isinstance(snapshot.get("image_sha256"), str) and bool(FULL_HASH.fullmatch(snapshot["image_sha256"])),
            "Candidate snapshot lacks its image context hash")
    files: dict[str, Any] = {}
    for path, row in entries.items():
        require(path == "/" or valid_file_path(path), "Invalid path in candidate snapshot")
        require(isinstance(row, dict) and type(row.get("type")) is int and row["type"] in FILESYSTEM_TYPES,
                "Invalid candidate entry type")
        if row["type"] != 8:
            continue
        require(path != "/", "Candidate root must be a directory")
        require(isinstance(row.get("sha256"), str) and bool(FULL_HASH.fullmatch(row["sha256"])),
                "Candidate file lacks a full SHA-256")
        require(type(row.get("size")) is int and row["size"] >= 0, "Invalid candidate file size")
        files[path] = row
    require(entries.get("/", {}).get("type") == 4, "Candidate snapshot lacks a directory root")
    require(type(snapshot.get("file_count")) is int and snapshot["file_count"] == len(files) and bool(files),
            "Candidate snapshot file count mismatch")
    return entries, files


def validate_receipt(receipt: dict[str, Any]) -> None:
    """Validate the exact v1 schema and distinguish full hashes from prefixes."""
    fields = {"schema_version", "partition", "coverage", "entries", "origin"}
    require(set(receipt).issubset(fields), "Unknown receipt field")
    require(type(receipt.get("schema_version")) is int and receipt["schema_version"] == SCHEMA_VERSION,
            "Unsupported receipt schema_version")
    require(receipt.get("partition") == "product", "Receipt must identify the PRODUCT partition")
    require(receipt.get("coverage") in ("complete", "partial"), "Receipt coverage must be complete or partial")
    origin = receipt.get("origin")
    require("origin" not in receipt or (isinstance(origin, str) and bool(ORIGIN_LABEL.fullmatch(origin))),
            "Receipt origin must be a short sanitized label")
    entries = receipt.get("entries")
    require(isinstance(entries, dict) and bool(entries), "Receipt has no file evidence")
    for path, row in entries.items():
        require(valid_file_path(path), "Invalid receipt path; use partition-relative POSIX paths")
        require(isinstance(row, dict) and set(row).issubset({"sha256", "sha256_prefix", "size"}),
                "Invalid receipt file row")
        require(("sha256" in row) != ("sha256_prefix" in row),
                "Each receipt row requires exactly one full hash or explicit prefix")
        if "sha256" in row:
            digest = row["sha256"]
            require(isinstance(digest, str) and bool(FULL_HASH.fullmatch(digest)),
                    "Receipt sha256 requires all 64 hexadecimal digits")
        else:
            prefix = row["sha256_prefix"]
            require(isinstance(prefix, str) and bool(HASH_PREFIX.fullmatch(prefix)),
                    "Receipt sha256_prefix requires 8 to 63 hexadecimal digits")
        require("size" not in row or (type(row["size"]) is int and row["size"] >= 0),
                "Invalid receipt file size")


def compare_receipt(snapshot: dict[str, Any], receipt: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Compare only regular-file evidence, never raw image or device equivalence."""
    validate_receipt(receipt)
    entries, files = regular_files(snapshot)
    expected = receipt["entries"]
    findings: dict[str, list[str]] = {}
    full_matches: list[str] = []
    consistent_prefixes: list[str] = []
    missing_from_receipt = sorted(set(files) - set(expected))
    for path, row in sorted(expected.items()):
        actual = files.get(path)
        if actual is None:
            findings[path] = ["not_regular_file" if path in entries else "missing_in_candidate"]
            continue
        conflicts = []
        if "size" in row and actual["size"] != row["size"]:
            conflicts.append("size_mismatch")
        digest = actual["sha256"].lower()
        if "sha256" in row:
            if digest != row["sha256"].lower():
                conflicts.append("sha256_mismatch")
        elif not digest.startswith(row["sha256_prefix"].lower()):
            conflicts.append("sha256_prefix_mismatch")
        if conflicts:
            findings[path] = conflicts
        elif "sha256" in row:
            full_matches.append(path)
        else:
            consistent_prefixes.append(path)
    if findings or (receipt["coverage"] == "complete" and missing_from_receipt):
        status, code = "receipt_mismatch", EXIT_MISMATCH
    elif receipt["coverage"] == "partial" or consistent_prefixes:
        status, code = "insufficient_receipt_coverage", EXIT_INCOMPLETE
    else:
        status, code = "complete_regular_file_content_match", EXIT_MATCHED
    return {
        "status": status,
        "partition": "product",
        "coverage_declared": receipt["coverage"],
        "origin_declared": receipt.get("origin"),
        "origin_authenticated": False,
        "candidate_snapshot_image_sha256_context": snapshot["image_sha256"],
        "candidate_regular_file_count": len(files),
        "receipt_entry_count": len(expected),
        "full_hash_match_count": len(full_matches),
        "matching_prefix_only_paths": consistent_prefixes,
        "candidate_paths_not_in_receipt": missing_from_receipt,
        "mismatches": findings,
        "validates_raw_image_bytes": False,
        "validates_metadata_or_verified_boot": False,
        "validates_device_or_runtime": False,
    }, code


def main(argv: list[str] | None = None) -> int:
    """Run optional independent receipt comparison without reading an image."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-tree", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        candidate, candidate_sha = load_json(args.candidate_tree)
        receipt, receipt_sha = load_json(args.receipt)
        report, code = compare_receipt(candidate, receipt)
        report["candidate_tree_json_sha256"] = candidate_sha
        report["receipt_json_sha256"] = receipt_sha
    except EvidenceError as exc:
        code = EXIT_INVALID
        report = {
            "status": "invalid_or_missing_evidence",
            "error": str(exc),
            "validates_raw_image_bytes": False,
            "validates_metadata_or_verified_boot": False,
            "validates_device_or_runtime": False,
        }
    print(json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())

