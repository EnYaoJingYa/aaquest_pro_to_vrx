"""Read-only acceptance test for the VRX 1154 vendor hardware baseline."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any, BinaryIO

CHUNK_BYTES = 8 * 1024 * 1024
HARDWARE_FILE_COUNT = 59
HARDWARE_DIRECTORIES = ("/etc/vintf/", "/lib64/hw/", "/lib/hw/", "/bin/hw/")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
FIXTURE_NAME = "vrx_1154_vendor_baseline.json"
# Separate original-only check: the immutable 59-file list and prefixes above
# are unchanged. These are the only two additional paths; no /lib scan.
_ORIGINAL_QVR_CLIENTS = (
    ("/lib/libqvrservice_client.qti.so", 195820,
     "10d231fe514f901811befea7c22f96e2fba294b378ae189f2fa64d42fb870b51"),
    ("/lib64/libqvrservice_client.qti.so", 338496,
     "d7a7590b0be2d11b60b662e25a95c6d75cbbd53329e8394fdab79fcd1d53808e"),
)


def _stream_hash(stream: BinaryIO) -> tuple[int, str]:
    """Return the count and SHA-256 of bytes read from the current position."""
    sha = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(CHUNK_BYTES), b""):
        size += len(chunk)
        sha.update(chunk)
    return size, sha.hexdigest()


def _valid_size(value: Any) -> bool:
    return type(value) is int and value > 0


def _valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and SHA256_RE.fullmatch(value) is not None


def _validate_fixture(fixture: Any) -> dict[str, Any]:
    """Reject malformed, incomplete or ambiguous baseline data."""
    if not isinstance(fixture, dict) or fixture.get("schema_version") != 1:
        raise ValueError("Unsupported baseline fixture schema.")
    if not _valid_size(fixture.get("image_bytes")) or not _valid_sha256(fixture.get("image_sha256")):
        raise ValueError("Missing or invalid reference image size/SHA-256.")
    files = fixture.get("hardware_files")
    if not isinstance(files, list) or len(files) != HARDWARE_FILE_COUNT:
        raise ValueError(f"The baseline fixture must contain all {HARDWARE_FILE_COUNT} files.")
    seen: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("Invalid hardware file record.")
        path = entry.get("path")
        if (
            not isinstance(path, str)
            or not path.startswith(HARDWARE_DIRECTORIES)
            or str(PurePosixPath(path)) != path
            or ".." in PurePosixPath(path).parts
            or path in seen
        ):
            raise ValueError("Unsafe or duplicate path in baseline fixture.")
        if not _valid_size(entry.get("bytes")) or not _valid_sha256(entry.get("sha256")):
            raise ValueError(f"Invalid size/SHA-256 for {path}.")
        seen.add(path)
    return fixture


def _read_ext4_files(stream: BinaryIO, fixture: dict[str, Any]) -> dict[str, Any]:
    """Hash only the recorded ext4 regular files; do not mount or extract."""
    from ext4 import Volume
    from ext4.inode import File

    stream.seek(0)
    volume = Volume(stream)
    files = fixture["hardware_files"]
    mismatches = []
    for expected in files:
        path = expected["path"]
        try:
            inode = volume.inode_at(path)
        except FileNotFoundError:
            mismatches.append({"path": path, "error": "missing"})
            continue
        if not isinstance(inode, File):
            mismatches.append({"path": path, "error": "not_regular_file"})
            continue
        size, sha256 = _stream_hash(inode.open())
        if (size, sha256) != (expected["bytes"], expected["sha256"]):
            mismatches.append({"path": path, "error": "content_mismatch", "bytes": size, "sha256": sha256})
    return {
        "matches": len(files) - len(mismatches),
        "expected": len(files),
        "mismatches": mismatches,
    }


def _read_original_qvr_clients(stream: BinaryIO) -> dict[str, Any]:
    """Reuse the regular-file reader for exactly two immutable stock pins."""
    exact = [{"path": path, "bytes": size, "sha256": digest}
             for path, size, digest in _ORIGINAL_QVR_CLIENTS]
    return _read_ext4_files(stream, {"hardware_files": exact})


def _check_image(image: Path, fixture: dict[str, Any], *, original: bool,
                 check_original_qvr_clients: bool = False) -> dict[str, Any]:
    """Verify the factory image, or compare only the candidate hardware subset."""
    if check_original_qvr_clients and not original:
        raise ValueError("The exact QVR client check requires the original stock image.")
    if not image.is_file():
        raise ValueError("Input must be a regular local image file.")
    with image.open("rb") as stream:
        if original:
            size, sha256 = _stream_hash(stream)
            hash_match = (size, sha256) == (fixture["image_bytes"], fixture["image_sha256"])
            if not hash_match:
                return {"status": "factory_image_mismatch", "bytes": size, "sha256": sha256}
            hardware = _read_ext4_files(stream, fixture)
            result = {
                "status": "verified_factory_baseline" if not hardware["mismatches"] else "factory_hardware_mismatch",
                "bytes": size,
                "sha256": sha256,
                "hardware": hardware,
            }
            if check_original_qvr_clients and not hardware["mismatches"]:
                qvr = _read_original_qvr_clients(stream)
                result["original_qvr_clients_exact_paths_only"] = qvr
                result["adapted_vendor_rebuilt"] = False
                if qvr["mismatches"]:
                    result["status"] = "factory_qvr_clients_mismatch"
            return result
        hardware = _read_ext4_files(stream, fixture)
        return {
            "status": "sampled_hardware_matches" if not hardware["mismatches"] else "candidate_hardware_mismatch",
            "hardware": hardware,
        }


def main(argv: list[str] | None = None) -> int:
    """Read local files only and return 0 for pass, 1 for mismatch, 2 for error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path, help="Original VRX 1154 raw ext4 vendor_b.img")
    parser.add_argument("--candidate", type=Path, help="Optional raw ext4 vendor image for subset comparison only")
    parser.add_argument("--ext4-root", type=Path, help="Local trusted Python ext4 1.3.1 package directory")
    parser.add_argument("--check-original-qvr-clients", action="store_true",
                        help="Also verify the two fixed QVR client files on the exact original stock image")
    args = parser.parse_args(argv)
    if args.check_original_qvr_clients and args.candidate is not None:
        parser.error("--check-original-qvr-clients is a separate original-only check; omit --candidate.")
    sys.dont_write_bytecode = True
    try:
        reference = Path(__file__).with_name(FIXTURE_NAME)
        fixture = _validate_fixture(json.loads(reference.read_text(encoding="utf-8")))
        if args.ext4_root is not None:
            package_root = args.ext4_root.resolve(strict=True)
            if not (package_root / "ext4" / "__init__.py").is_file():
                raise ValueError("--ext4-root must contain the trusted ext4 package.")
            sys.path.insert(0, str(package_root))
        result = {"stock": _check_image(args.stock, fixture, original=True,
                                       check_original_qvr_clients=args.check_original_qvr_clients)}
        if result["stock"]["status"] != "verified_factory_baseline":
            print(json.dumps(result, indent=2))
            return 1
        if args.candidate is not None:
            result["candidate_subset_only"] = _check_image(args.candidate, fixture, original=False)
            if result["candidate_subset_only"]["status"] != "sampled_hardware_matches":
                print(json.dumps(result, indent=2))
                return 1
    except Exception as exc:
        print(json.dumps({"status": "error", "type": type(exc).__name__, "message": str(exc)}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
