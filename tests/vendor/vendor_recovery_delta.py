"""Read-only vendor recovery map; hashes only, never builds from readback bytes."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
from typing import BinaryIO, Any

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
TABLE_SHA = "b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb"
STOCK_SHA = "684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b"
TARGET_SHA = "03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb"
LENGTH = 874868736
EXCLUDED = re.compile(r"(?:calibr|persist|identity|secret|keystore|keymaster|credential|cert|/keys?/|thermal|poweropt|/selinux/|/build\.prop$)", re.I)


def require(ok: bool, message: str) -> None:
    """Fail rather than treating partial comparison as complete."""
    if not ok:
        raise ValueError(message)


class BoundedReader(io.RawIOBase):
    """Expose only a single reviewed partition range of an existing raw file."""
    def __init__(self, source: BinaryIO, start: int, size: int) -> None:
        require(type(start) is int and type(size) is int and start >= 0 and size >= 0, "Invalid range")
        self.source, self.start, self.size, self.position = source, start, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = 0) -> int:
        require(whence in (0, 1, 2), "Invalid seek origin")
        new_position = offset + (0 if whence == 0 else self.position if whence == 1 else self.size)
        require(0 <= new_position <= self.size, "Seek outside vendor range")
        self.position = new_position
        return new_position

    def readinto(self, buffer: Any) -> int:
        count = min(len(buffer), self.size - self.position)
        self.source.seek(self.start + self.position)
        data = self.source.read(count)
        require(len(data) == count, "Truncated input")
        buffer[:count] = data
        self.position += count
        return count


def digest_stream(stream: BinaryIO) -> str:
    """Read and hash the bounded bytes without saving contents."""
    digest = hashlib.sha256()
    for data in iter(lambda: stream.read(4 * 1024 * 1024), b""):
        digest.update(data)
    return digest.hexdigest()


def fingerprint(path: Path) -> tuple[int, int, int, int]:
    """Detect replacement or content-size/time changes during the read."""
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def inventory(volume: Any) -> dict[str, dict[str, Any]]:
    """Inventory names and inode metadata without following symlinks."""
    from ext4.inode import Directory, File
    output: dict[str, dict[str, Any]] = {}
    visited: set[int] = set()

    def visit(path: str, inode: Any, depth: int) -> None:
        require(depth <= 32, "Excessive directory depth")
        require(inode.i_no not in visited, "Directory cycle or alias")
        visited.add(inode.i_no)
        for entry, _ in inode.opendir():
            if entry.is_fake_entry:
                continue
            name = entry.name_str
            require(name not in (".", "..") and "/" not in name, "Invalid entry")
            absolute = path.rstrip("/") + "/" + name
            require(absolute not in output, "Duplicate entry")
            child = volume.inodes[entry.inode]
            excluded = bool(EXCLUDED.search(absolute))
            row: dict[str, Any] = {
                "type": type(child).__name__, "bytes": int(child.i_size),
                "inode": int(entry.inode), "mode": int.from_bytes(child.i_mode, "little"),
                "uid": int(child.i_uid), "gid": int(child.i_gid),
                "content_scope": "excluded_sensitive_or_policy" if excluded else "metadata_only",
            }
            if not excluded and isinstance(child, File):
                row["sha256"] = digest_stream(child.open())
                row["content_scope"] = "ordinary_file_hashed"
            output[absolute] = row
            if isinstance(child, Directory):
                visit(absolute, child, depth + 1)
    visit("/", volume.inode_at("/"), 0)
    return output


def compare(stock: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Do not claim equal contents for excluded or non-regular entries."""
    common = stock.keys() & current.keys()
    content_changes = {}
    metadata_changes = {}
    equal_hashed = []
    excluded = []
    for path in sorted(common):
        a, b = stock[path], current[path]
        metadata_fields = ("type", "bytes", "inode", "mode", "uid", "gid")
        differences = {key: [a[key], b[key]] for key in metadata_fields if a[key] != b[key]}
        if differences:
            metadata_changes[path] = differences
        if "sha256" in a and "sha256" in b:
            if a["sha256"] == b["sha256"]:
                equal_hashed.append(path)
            else:
                content_changes[path] = {"stock_sha256": a["sha256"], "readback_sha256": b["sha256"]}
        elif "excluded" in a["content_scope"] or "excluded" in b["content_scope"]:
            excluded.append(path)
    return {"stock_entries": len(stock), "readback_entries": len(current),
            "added": sorted(current.keys() - stock.keys()), "removed": sorted(stock.keys() - current.keys()),
            "equal_hashed_regular_file_count": len(equal_hashed),
            "equal_hashed_regular_files": equal_hashed, "changed_regular_files": content_changes,
            "metadata_changes": metadata_changes, "excluded_content_paths": excluded}


def main() -> int:
    """Verify locked inputs, compare ordinary contents and print a receipt."""
    sys.path[:0] = [str(ROOT / "toolchain/local/python-ext4"), str(ROOT / "tests/vendor")]
    from ext4 import Volume
    from partition_scope import inspect_stock_metadata
    stock_path = ROOT / "inputs/blobs/vrx_1154/vrx_vendor_b.img"
    readback = ROOT.parents[2] / "vrx_device_firmware_backup/vrx_to_quest_Readback/GeekFlashTool_Readback_20261218033102366/super.img"
    before = [fingerprint(p) for p in (stock_path, readback)]
    require(before[0][2] == LENGTH and before[1][2] == 6442450944, "Unexpected source lengths")
    with stock_path.open("rb") as stock_file, readback.open("rb") as current_file:
        require(digest_stream(stock_file) == STOCK_SHA, "Wrong factory vendor input")
        metadata = inspect_stock_metadata(current_file, before[1][2])
        layouts = {row["metadata_index"]: row for row in metadata["layouts_by_metadata_index"]}
        for index in (0, 1):
            require(layouts[index]["primary_backup_identical"] and layouts[index]["metadata_tables_sha256"] == TABLE_SHA,
                    "Unreviewed manual readback table")
        rows = [p for p in layouts[1]["logical_partitions"] if p["name"] == "vendor_b"]
        require(len(rows) == 1 and rows[0]["bytes"] == LENGTH and len(rows[0]["extents"]) == 1, "Unreviewed vendor extent count")
        extent = rows[0]["extents"][0]
        require(extent == {"logical_offset_bytes": 0, "bytes": LENGTH, "type": "linear", "backing_device": "super",
                           "physical_offset_bytes": 3519021056}, "Changed vendor extent")
        bounded = io.BufferedReader(BoundedReader(current_file, extent["physical_offset_bytes"], LENGTH))
        require(digest_stream(bounded) == TARGET_SHA, "Current vendor base does not match approved reference")
        stock_file.seek(0)
        bounded.seek(0)
        result = compare(inventory(Volume(stock_file)), inventory(Volume(bounded)))
    require(before == [fingerprint(p) for p in (stock_path, readback)], "Inputs changed during comparison")
    print(json.dumps({"schema": 1, "scope": "vendor_b_regular_base_offline_recovery_map",
                      "readback_used_only_as_comparison": True, "device_accessed": False,
                      "vendor_image_built": False, "full_image_equal": False,
                      "symlink_targets_xattrs_and_timestamps_verified": False,
                      "stock_sha256": STOCK_SHA, "vendor_base_sha256": TARGET_SHA,
                      "comparison": result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}))
        raise SystemExit(2)