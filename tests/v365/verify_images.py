"""Read-only V365 image byte verifier; this is not a build or device validator."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

PARTITIONS = ("system", "system_ext", "product", "vendor", "odm")
DEFAULT_MANIFEST = Path(__file__).resolve().parents[2] / "manifests" / "images-v365.json"


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys rather than silently accepting the last value."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate manifest key: {key}")
        result[key] = value
    return result


def load_manifest(path: Path) -> dict[str, Any]:
    """Require all five reference hashes and sizes from the historical manifest."""
    with path.open("r", encoding="utf-8-sig") as stream:
        manifest = json.load(stream, object_pairs_hook=_unique_object)
    if not isinstance(manifest, dict) or manifest.get("version") != "V365":
        raise ValueError("Manifest must identify version V365")
    images = manifest.get("images")
    if not isinstance(images, dict) or set(images) != set(PARTITIONS):
        raise ValueError("Manifest must contain exactly the five V365 image records")
    for name in PARTITIONS:
        record = images[name]
        if not isinstance(record, dict):
            raise ValueError(f"Invalid record: {name}")
        digest, size = record.get("sha256"), record.get("size_bytes")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-fA-F]{64}", digest) is None:
            raise ValueError(f"Invalid SHA-256: {name}")
        if type(size) is not int or size <= 0:
            raise ValueError(f"Invalid size_bytes: {name}")
    return manifest


def _hash_file(path: Path) -> tuple[str, int, bool]:
    """Stream bytes read-only and detect ordinary changes during the read."""
    digest = hashlib.sha256()
    length = 0
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            length += len(chunk)
        after = os.fstat(stream.fileno())
    stable = (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
    return digest.hexdigest(), length, stable and length == after.st_size


def verify_images(manifest_path: Path, output_dir: Path) -> dict[str, Any]:
    """Check five output byte identities without claiming source-build provenance."""
    result: dict[str, Any] = {
        "schema_version": 1,
        "target": "V365",
        "manifest": str(manifest_path),
        "output_dir": str(output_dir),
        "status": "rejected",
        "historical_byte_match": False,
        "fresh_source_build_verified": False,
        "factory_baseline_verified": False,
        "factory_to_v365_install_verified": False,
        "super_layout_verified": False,
        "on_device_state": "unknown_not_read",
        "function_and_performance_verified": False,
        "complete_delivery_verified": False,
        "limitations": [
            "Byte equality cannot distinguish rebuilt images from copies of old images.",
            "Factory VRX input provenance and compatibility are not checked here.",
            "No super metadata, flashing, device reads or runtime checks are performed.",
        ],
        "images": {},
        "errors": [],
    }
    try:
        manifest = load_manifest(manifest_path)
    except (OSError, ValueError, TypeError) as exc:
        result["errors"].append(f"manifest_invalid: {exc}")
        return result
    for name in PARTITIONS:
        expected = manifest["images"][name]
        path = output_dir / f"{name}.img"
        entry: dict[str, Any] = {
            "path": str(path),
            "expected_sha256": expected["sha256"].lower(),
            "expected_size_bytes": expected["size_bytes"],
            "match": False,
            "errors": [],
        }
        result["images"][name] = entry
        try:
            if path.is_symlink():
                entry["errors"].append("symlink_not_accepted")
            elif not path.is_file():
                entry["errors"].append("missing_regular_file")
            else:
                digest, size, stable = _hash_file(path)
                entry.update(actual_sha256=digest, actual_size_bytes=size)
                if not stable:
                    entry["errors"].append("file_changed_during_read")
                if size != expected["size_bytes"]:
                    entry["errors"].append("size_mismatch")
                if digest != expected["sha256"].lower():
                    entry["errors"].append("sha256_mismatch")
        except OSError as exc:
            entry["errors"].append(f"read_failed: {exc}")
        entry["match"] = not entry["errors"]
    result["historical_byte_match"] = all(result["images"][name]["match"] for name in PARTITIONS)
    if result["historical_byte_match"]:
        result["status"] = "historical_bytes_match_only"
    else:
        result["errors"].append("one_or_more_required_images_failed")
    return result


def main(argv: list[str] | None = None) -> int:
    """Print a JSON report; exit 0 means byte-match only, never build completion."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--images-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    result = verify_images(args.manifest, args.images_dir)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["historical_byte_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
