r"""Verify exactly one private raw SYSTEM_EXT_B candidate against pinned B-base evidence.

Example (from the project root, after an actual image has been built privately):
    python -I -B tools/verify_system_ext_b_candidate.py --private-root E:\PrivateBuilds --candidate new-run/images/system_ext_b.img

Choose an existing, owner-restricted Windows directory on a local fixed drive;
this tool does not audit ACLs or move data. A missing path fails closed. A match
only establishes B-base byte equality. It does not establish build provenance,
runtime behavior, device integrity validation, deployment or release readiness.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import stat
import sys
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Iterator

RECEIPT_RELATIVE = Path("tests/package_validation/readback_b_base_receipt.json")
EXPECTED_BYTES = 1_357_778_944
EXPECTED_SHA256 = "ab1fcbb19d96de4d52d656e2183a2771a9d9e29e47c61896bf0d7c41d96241f4"
EXPECTED_EVIDENCE = "manual_readback_regular_b_base_logical_hashes_not_merged_runtime"
CANDIDATE_NAMES = {"system_ext_b.img", "system_ext.img"}
READ_CHUNK = 1024 * 1024
MAX_RECEIPT_BYTES = 64 * 1024


class VerificationError(Exception):
    """An input failed a check; its private path is never in the message."""


def _safe_parts(parts: tuple[str, ...]) -> bool:
    return all(
        part not in (".", "..")
        and ":" not in part
        and not part.endswith((".", " "))
        and not PureWindowsPath(part).is_reserved()
        for part in parts
    )


def _is_reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _validate_path(path: Path, *, directory: bool = False) -> os.stat_result:
    """Check the entire existing path, without following links or junctions."""
    names = path.parts[1:]
    current = Path(path.anchor)
    root_info = current.lstat()
    if _is_reparse(root_info) or not stat.S_ISDIR(root_info.st_mode):
        raise VerificationError("The drive root is not an ordinary directory.")
    info = root_info
    for index, part in enumerate(names):
        current /= part
        info = current.lstat()
        if _is_reparse(info):
            raise VerificationError("Symlinks and reparse points are not accepted.")
        if (index != len(names) - 1 or directory) and not stat.S_ISDIR(info.st_mode):
            raise VerificationError("The input path contains a non-directory.")
    if not directory and (
        not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_ino == 0
    ):
        raise VerificationError("The input must be a regular, single-link file.")
    return info


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
        info.st_mtime_ns, info.st_ctime_ns, getattr(info, "st_file_attributes", 0),
    )


def _private_candidate(root_arg: str, candidate_arg: str) -> Path:
    root = Path(root_arg)
    candidate = Path(candidate_arg)
    if (not re.fullmatch(r"[a-zA-Z]:\\", root.anchor)
            or len(root.parts) < 2 or not _safe_parts(root.parts[1:])):
        raise VerificationError("Use an absolute owner-restricted private Windows directory.")
    if ctypes.windll.kernel32.GetDriveTypeW(root.anchor) != 3:  # DRIVE_FIXED
        raise VerificationError("The private root must be on a local fixed drive.")
    if (
        candidate.anchor
        or not candidate.parts
        or not _safe_parts(candidate.parts)
        or candidate.name.lower() not in CANDIDATE_NAMES
    ):
        raise VerificationError("Use a relative path to system_ext_b.img or system_ext.img.")
    _validate_path(root, directory=True)
    return root / candidate


@contextmanager
def _open_read_only(path: Path) -> Iterator[BinaryIO]:
    """Open without following a final reparse point or sharing with writers."""
    import msvcrt

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel32.CreateFileW
    open_file.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    open_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    get_path = kernel32.GetFinalPathNameByHandleW
    get_path.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    get_path.restype = wintypes.DWORD
    get_attributes = kernel32.GetFileInformationByHandleEx
    get_attributes.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    get_attributes.restype = wintypes.BOOL

    generic_read = 0x80000000
    share_read_only = 1
    open_existing = 3
    flag_open_reparse_point = 0x00200000
    flag_sequential_scan = 0x08000000
    handle = open_file(
        str(path), generic_read, share_read_only, None, open_existing,
        flag_open_reparse_point | flag_sequential_scan, None,
    )
    if handle == ctypes.c_void_p(-1).value:
        raise VerificationError("The input could not be opened read-only without writers.")
    try:
        attrs = (wintypes.DWORD * 2)()
        file_attribute_tag_info = 9
        if not get_attributes(handle, file_attribute_tag_info, ctypes.byref(attrs), ctypes.sizeof(attrs)):
            raise VerificationError("The input file attributes could not be confirmed.")
        if attrs[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise VerificationError("The opened input is a reparse point.")
        final_path = ctypes.create_unicode_buffer(32768)
        count = get_path(handle, final_path, len(final_path), 0)
        if count == 0 or count >= len(final_path):
            raise VerificationError("The final file path could not be confirmed.")
        canonical_name = final_path.value.removeprefix("\\\\?\\")
        if os.path.normcase(canonical_name) != os.path.normcase(str(path)):
            raise VerificationError("The opened input did not resolve to the requested local path.")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close_handle(handle)
        raise
    with os.fdopen(fd, "rb") as stream:
        yield stream


def _assert_stable(path: Path, stream: BinaryIO, before: os.stat_result) -> None:
    if _stamp(os.fstat(stream.fileno())) != _stamp(before):
        raise VerificationError("The input changed or was replaced during verification.")
    if _stamp(_validate_path(path)) != _stamp(before):
        raise VerificationError("The input path changed during verification.")


def _validate_reference(project_root: Path) -> None:
    reference = project_root / RECEIPT_RELATIVE
    before = _validate_path(reference)
    if not 0 < before.st_size <= MAX_RECEIPT_BYTES:
        raise VerificationError("The pinned B evidence has an invalid length.")
    with _open_read_only(reference) as stream:
        _assert_stable(reference, stream, before)
        content = stream.read(MAX_RECEIPT_BYTES + 1)
        _assert_stable(reference, stream, before)
    if len(content) != before.st_size:
        raise VerificationError("The pinned B evidence changed while being read.")
    report = json.loads(content.decode("utf-8-sig"))
    if not isinstance(report, dict):
        raise VerificationError("The B evidence does not match the pinned facts.")
    partitions = report.get("partitions")
    row = partitions.get("system_ext_b") if isinstance(partitions, dict) else None
    if (
        report.get("schema") != 1
        or report.get("evidence_type") != EXPECTED_EVIDENCE
        or report.get("independent_fastbootd_slot") != "_b"
        or report.get("metadata_index") != 1
        or report.get("snapshot_merge_verified") is not False
        or report.get("current_running_payload_verified") is not False
        or not isinstance(row, dict)
        or row.get("logical_bytes") != EXPECTED_BYTES
        or row.get("physical_bytes_read") != EXPECTED_BYTES
        or row.get("base_sha256") != EXPECTED_SHA256
    ):
        raise VerificationError("The B evidence does not match the pinned facts.")


def _compare(candidate: Path, project_root: Path, report: dict[str, bool]) -> None:
    before = _validate_path(candidate)
    if before.st_size != EXPECTED_BYTES:
        raise VerificationError("Candidate length does not match the pinned B reference.")
    report["size_matches"] = True
    _validate_reference(project_root)
    report["reference_matches_pin"] = True
    with _open_read_only(candidate) as stream:
        _assert_stable(candidate, stream, before)
        digest = hashlib.sha256()
        remaining = EXPECTED_BYTES
        while remaining:
            chunk = stream.read(min(READ_CHUNK, remaining))
            if not chunk:
                raise VerificationError("Candidate ended before the pinned length.")
            digest.update(chunk)
            remaining -= len(chunk)
        _assert_stable(candidate, stream, before)
    report["candidate_stable"] = True
    if digest.hexdigest() != EXPECTED_SHA256:
        raise VerificationError("Candidate SHA-256 does not match the pinned B reference.")
    report["sha256_matches"] = True
    report["regular_b_base_byte_match"] = True


def main(argv: list[str] | None = None) -> int:
    """Write a path-free Boolean verification receipt, or exit nonzero."""
    parser = argparse.ArgumentParser(
        description="Read-only size and SHA-256 check of one raw SYSTEM_EXT_B image.",
        epilog="Does not read the reference super, build an image, or approve deployment.",
    )
    parser.add_argument("--private-root", required=True, help="Owner-restricted local Windows directory.")
    parser.add_argument("--candidate", required=True, help="Relative .img path under --private-root.")
    args = parser.parse_args(argv)
    report = dict.fromkeys(
        ("reference_matches_pin", "size_matches", "candidate_stable", "sha256_matches",
         "regular_b_base_byte_match"),
        False,
    )
    try:
        if os.name != "nt":
            raise VerificationError("This verifier requires Windows.")
        candidate = _private_candidate(args.private_root, args.candidate)
        _compare(candidate, Path(__file__).resolve().parents[1], report)
    except VerificationError as exc:
        print(str(exc), file=sys.stderr)
    except FileNotFoundError:
        print("Candidate or pinned B evidence is missing.", file=sys.stderr)
    except (OSError, ValueError):
        print("Candidate or pinned B evidence could not be safely verified.", file=sys.stderr)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["regular_b_base_byte_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
