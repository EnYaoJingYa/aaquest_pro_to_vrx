"""Generate a bounded stock SYSTEM_EXT UI payload and optionally verify it.

The "build" operation has only one input image: locked Quest Pro v74 donor
SYSTEM_EXT. The "verify" operation only compares allowlisted APKs against the
manual B-base readback and does not create payloads from the readback.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tarfile
from typing import Any, BinaryIO

PROJECT = Path(__file__).resolve().parents[2]
RUN_ROOT = PROJECT / "out/system_recovery"
READER = PROJECT / "toolchain/local/python-ext4"
DONOR = PROJECT / "inputs/quest_pro_v74/partitions/quest_system_ext.img"
DONOR_SHA = "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b"
DONOR_SIZE = 1_357_778_944
READER_SHA = "a416e4d414aaef75214b3c977692275ec0b9351b0a59edcdd90237cfbc52275a"
CRC_SHA = "15bcc02b5bbab49ec983cef4ccc7d9f42ef1f111935943a8e2b392ed1f8a7e13"
B_TABLE_SHA = "b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb"
FILES = {
    "/priv-app/ShellEnv/ShellEnv.apk": 22_254_942,
    "/priv-app/SpatialPersistenceService/SpatialPersistenceService.apk": 21_891_990,
    "/priv-app/SystemUX/SystemUX.apk": 27_408_107,
}
CANDIDATE_NAME = "system-ext-stock-ui.tar"
CHUNK = 1 << 20
REPARSE_POINT = 0x400


def require(condition: bool, error: str) -> None:
    """Stop instead of replacing a missing or mismatched input."""
    if not condition:
        raise ValueError(error)


def regular(path: Path) -> Path:
    """Reject file and parent reparse points before opening scoped files."""
    for item in (path, *path.parents):
        require(not getattr(item.lstat(), "st_file_attributes", 0) & REPARSE_POINT
                and not item.is_symlink(), f"Reparse point rejected: {item.name}")
    require(stat.S_ISREG(path.lstat().st_mode), f"Not a regular file: {path.name}")
    return path


def checked_run(name: str, *, fresh: bool) -> Path:
    """Resolve a fresh build or existing verification directory inside out."""
    require(re.fullmatch(r"system-ext-stock-ui-[a-z0-9-]{1,30}", name) is not None,
            "Invalid allowlisted run-name form")
    run = RUN_ROOT / name
    require(run.resolve().is_relative_to(PROJECT / "out"), "Output escaped project")
    for item in (run, RUN_ROOT, PROJECT / "out", PROJECT, PROJECT / "src"):
        if item.exists() or item.is_symlink():
            require(item.is_dir() and not item.is_symlink()
                    and not getattr(item.lstat(), "st_file_attributes", 0) & REPARSE_POINT,
                    "Output reparse point or wrong file type")
    require(run.exists() is not fresh, "Fresh build directory or existing comparison directory expected")
    return run


def sha_stream(stream: BinaryIO) -> str:
    """Read and hash a scoped stream in bounded chunks."""
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(CHUNK), b""):
        digest.update(block)
    return digest.hexdigest()


def sha_file(path: Path) -> str:
    """Get a scoped regular-file hash without modifying it."""
    with regular(path).open("rb") as stream:
        return sha_stream(stream)


def load_ext4() -> Any:
    """Import only the pinned offline filesystem reader."""
    digest = hashlib.sha256()
    for item in sorted(READER.rglob("*.py")):
        if "__pycache__" not in item.parts:
            digest.update(item.relative_to(READER).as_posix().encode() + b"\0")
            digest.update(bytes.fromhex(sha_file(item)))
    require(digest.hexdigest() == READER_SHA, "ext4 Python reader hash mismatch")
    require(sha_file(READER / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_SHA,
            "ext4 CRC module hash mismatch")
    sys.path.insert(0, str(READER))
    import ext4
    return ext4


def file_metadata(inode: Any, expected_bytes: int) -> dict[str, int]:
    """Verify the fixed ordinary APK file type, size, and permissions."""
    mode = int(getattr(inode.i_mode, "value", inode.i_mode))
    linux = inode.osd2.linux2
    uid = int(inode.i_uid) | (int(linux.l_i_uid_high) << 16)
    gid = int(inode.i_gid) | (int(linux.l_i_gid_high) << 16)
    size = int(inode.i_size)
    require(mode == 0o100644 and uid == 0 and gid == 0, "Unexpected APK metadata")
    require(size == expected_bytes, "Unexpected APK length")
    return {"bytes": size, "mode": mode & 0o777, "uid": uid, "gid": gid}


def inspect_tar(path: Path) -> dict[str, dict[str, Any]]:
    """Verify the allowlist and hash every archived file, without extracting."""
    result: dict[str, dict[str, Any]] = {}
    with tarfile.open(regular(path), "r:") as archive:
        require([item.name for item in archive.getmembers()] == [p.lstrip("/") for p in FILES],
                "Unexpected archive entries or order")
        for name, size in FILES.items():
            entry = archive.getmember(name.lstrip("/"))
            require(entry.isfile() and (entry.size, entry.mode, entry.uid, entry.gid, entry.mtime)
                    == (size, 0o644, 0, 0, 0) and not entry.pax_headers,
                    "Unexpected archive metadata")
            content = archive.extractfile(entry)
            require(content is not None, "Archive file missing")
            with content:
                result[name] = {"bytes": size, "mode": entry.mode, "uid": entry.uid,
                                "gid": entry.gid, "sha256": sha_stream(content)}
    return result


def save(path: Path, report: dict[str, Any]) -> None:
    """Write a fresh receipt, never overwrite earlier evidence."""
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(json.dumps(report, indent=2, sort_keys=True))


def build(run: Path) -> None:
    """Assemble still-stock UI app bytes from donor without reference access."""
    require(regular(DONOR).stat().st_size == DONOR_SIZE and sha_file(DONOR) == DONOR_SHA,
            "Not the exact locked v74 donor")
    ext4 = load_ext4()
    run.mkdir(parents=True, exist_ok=False)
    archive_path = run / CANDIDATE_NAME
    with DONOR.open("rb") as stream, tarfile.open(archive_path, "x", format=tarfile.USTAR_FORMAT) as archive:
        volume = ext4.Volume(stream)
        for path, size in FILES.items():
            inode = volume.inode_at(path)
            meta = file_metadata(inode, size)
            entry = tarfile.TarInfo(path.lstrip("/"))
            entry.size, entry.mode, entry.uid, entry.gid = size, meta["mode"], meta["uid"], meta["gid"]
            entry.mtime = 0
            with inode.open() as content:
                archive.addfile(entry, content)
    report = {
        "status": "stock_system_ext_ui_subset_built",
        "build_image_inputs": ["inputs/quest_pro_v74/partitions/quest_system_ext.img"],
        "donor_sha256": DONOR_SHA, "artifact_sha256": sha_file(archive_path),
        "artifact_bytes": archive_path.stat().st_size, "files": inspect_tar(archive_path),
        "readback_used_as_build_input": False, "image_built": False,
        "xattrs_archived": False, "deployable": False,
    }
    save(run / "build.json", report)


class ExtentView:
    """Expose one bounded liblp logical partition through an ext4 read API."""

    def __init__(self, backing: BinaryIO, extents: list[dict[str, Any]], length: int) -> None:
        self.backing = backing
        self.extents = extents
        self.starts = [item["logical_offset_bytes"] for item in extents]
        self.length = length
        self.position = 0

    def tell(self) -> int:
        """Return the position in partition bytes."""
        return self.position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        """Reject any read seeking outside this partition."""
        require(whence in (os.SEEK_SET, os.SEEK_CUR, os.SEEK_END), "Wrong seek mode")
        new = offset + {os.SEEK_SET: 0, os.SEEK_CUR: self.position, os.SEEK_END: self.length}[whence]
        require(0 <= new <= self.length, "Seek escaped selected extents")
        self.position = new
        return new

    def peek(self, amount: int = 0) -> bytes:
        """Read without advancing the logical position."""
        cursor = self.position
        try:
            return self.read(max(1, amount))
        finally:
            self.position = cursor

    def read(self, amount: int = -1) -> bytes:
        """Read only validated mapped bytes or synthesized zero extents."""
        if amount == -1:
            amount = self.length - self.position
        require(0 <= amount <= 8 * CHUNK, "Read request exceeds restricted view")
        remaining = min(amount, self.length - self.position)
        blocks = []
        while remaining:
            index = bisect_right(self.starts, self.position) - 1
            require(index >= 0, "Logical read before mapped extents")
            extent = self.extents[index]
            offset = self.position - self.starts[index]
            available = min(remaining, extent["bytes"] - offset)
            require(available > 0, "Gap in logical extent map")
            if extent["type"] == "linear":
                self.backing.seek(extent["physical_offset_bytes"] + offset)
                block = self.backing.read(available)
                require(len(block) == available, "Short logical extent read")
            else:
                require(extent["type"] == "zero", "Unexpected extent type")
                block = bytes(available)
            blocks.append(block)
            self.position += available
            remaining -= available
        return b"".join(blocks)


def verify(run: Path) -> bool:
    """Compare actual built files with the approved B-base readback only."""
    archived = inspect_tar(run / CANDIDATE_NAME)
    ext4 = load_ext4()
    sys.path.insert(0, str(PROJECT / "tests/package_validation"))
    from measure_readback_b_base import (
        EXPECTED_FILE_BYTES, READBACK, _choose, _fingerprint, _read_json, _regular_path, _slots,
        DEFAULT_RECEIPT, LIVE_TYPE, inspect_stock_metadata,
    )
    manual = _regular_path(PROJECT, READBACK)
    anchor = _fingerprint(regular(manual).lstat())
    require(anchor[2] == EXPECTED_FILE_BYTES, "Manual reference geometry changed")
    evidence = _read_json(DEFAULT_RECEIPT)["live"]
    require(evidence["evidence_type"] == LIVE_TYPE and evidence["active_slot"] == "_b",
            "Missing independent B receipt")
    sizes = _slots(evidence["partition_size_bytes"], "_b")
    rows = {}
    with manual.open("rb", buffering=0) as stream:
        require(_fingerprint(os.fstat(stream.fileno())) == anchor, "Readback changed before open")
        metadata = inspect_stock_metadata(stream, anchor[2])
        maps, _ = _choose(metadata, B_TABLE_SHA, sizes)
        length = sizes["system_ext_b"]
        require(length == DONOR_SIZE, "Unexpected B-base system_ext length")
        volume = ext4.Volume(ExtentView(stream, maps["system_ext_b"], length))
        for path, size in FILES.items():
            try:
                inode = volume.inode_at(path)
                entry = file_metadata(inode, size)
                with inode.open() as content:
                    entry["sha256"] = sha_stream(content)
                rows[path] = {"target": entry, "matches_archive": entry == archived[path]}
            except (ValueError, FileNotFoundError) as exc:
                rows[path] = {"matches_archive": False, "error": str(exc)}
        require(_fingerprint(os.fstat(stream.fileno())) == anchor, "Readback changed during verification")
    require(_fingerprint(manual.lstat()) == anchor, "Readback path changed")
    matched = all(row["matches_archive"] for row in rows.values())
    save(run / "compare-b-base.json", {
        "status": "allowlisted_files_match" if matched else "allowlisted_file_mismatch",
        "target_kind": "manual_readback_system_ext_b_base_not_merged_runtime",
        "archive_sha256": sha_file(run / CANDIDATE_NAME), "matches_entire_partition": False,
        "authenticated_runtime": False, "files": rows,
    })
    return matched


def main() -> int:
    """Parse the bounded build or comparison operation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build", "verify"))
    parser.add_argument("--run-name", required=True)
    args = parser.parse_args()
    run = checked_run(args.run_name, fresh=args.mode == "build")
    if args.mode == "build":
        build(run)
        return 0
    return 0 if verify(run) else 2


if __name__ == "__main__":
    raise SystemExit(main())
