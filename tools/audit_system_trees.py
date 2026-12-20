"""Read-only SYSTEM and SYSTEM_EXT tree and shared-block audit for the manual B base."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, BinaryIO

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("tools", "tests/package_validation", "toolchain/local/python-ext4")]
from ext4 import Volume
from measure_readback_b_base import _choose, _digest_extents, _slots
from check_vendor_partition_scope import inspect_stock_metadata
from verify_active_slot import _read_json
from verify_odm_b_readback import EXPECTED_BYTES, READBACK, TABLE_SHA, require, stream_sha
from verify_slot_sizes import DEFAULT_RECEIPT, LIVE_TYPE

SYSTEM_BASE_SHA = "ad596d8e1056a292d38934cef95167c3d3f0b514b1261703db9fbe4710924fb4"
STOCK_EXT = "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b"
TIMES = ("atime", "ctime", "mtime", "crtime")


def digest_json(data: Any) -> str:
    """Return a stable digest without publishing opaque attributes."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Window(io.RawIOBase):
    """Read only the authenticated partition within super."""

    def __init__(self, stream: BinaryIO, start: int, size: int) -> None:
        self.source, self.start, self.size, self.pos = stream, start, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = 0) -> int:
        require(whence in (0, 1, 2), "Invalid seek origin")
        pos = (0, self.pos, self.size)[whence] + offset
        require(0 <= pos <= self.size, "Seek outside partition")
        self.pos = pos
        return pos

    def readinto(self, dest: bytearray) -> int:
        self.source.seek(self.start + self.pos)
        count = self.source.readinto(memoryview(dest)[:self.size - self.pos])
        self.pos += count
        return count


def compare_bytes(source: BinaryIO, backup: BinaryIO, anchor: dict) -> dict:
    """Compare the complete linear base, including filesystem slack and the footer."""
    size = anchor["bytes"]
    target = Window(backup, anchor["offset"], size)
    require(source.seek(0, 2) == size, "Partition size mismatch")
    source.seek(0)
    offset = 0
    first = None
    while offset < size:
        length = min(4 * 1024 * 1024, size - offset)
        left, right = source.read(length), target.read(length)
        require(len(left) == len(right) == length, "Truncated comparison")
        if left != right and first is None:
            first = offset + next(i for i, (a, b) in enumerate(zip(left, right)) if a != b)
        offset += length
    return {"bytes_compared": offset, "matches_bytes": first is None, "first_difference": first}


def blocks(volume: Volume) -> int:
    """Count ext4 blocks, excluding the partition footer."""
    sb = volume.superblock
    return sb.s_blocks_count_lo | sb.s_blocks_count_hi << 32


def reference(stream: BinaryIO, partition: str) -> tuple[Volume, dict]:
    """Authenticate the active B metadata and selected linear range before parsing."""
    receipt = _read_json(DEFAULT_RECEIPT)["live"]
    require(receipt["evidence_type"] == LIVE_TYPE and receipt["active_slot"] == "_b", "Slot identity")
    require(stream.seek(0, 2) == EXPECTED_BYTES, "Unexpected manual super length")
    stream.seek(0)
    metadata = inspect_stock_metadata(stream, EXPECTED_BYTES)
    selected, cow = _choose(metadata, TABLE_SHA, _slots(receipt["partition_size_bytes"], "_b"))
    spans = selected[partition]
    require(len(spans) == 1 and spans[0]["type"] == "linear", "Expected single linear range")
    sha, length, physical = _digest_extents(stream, spans)
    pin = _read_json(ROOT / "tests/package_validation/readback_b_base_receipt.json")["partitions"][partition]
    require(sha == pin["base_sha256"] and length == physical == pin["logical_bytes"], "B range identity")
    offset = spans[0]["physical_offset_bytes"]
    volume = Volume(io.BufferedReader(Window(stream, offset, length)))
    require(blocks(volume) * volume.block_size <= length, "Filesystem outside verified partition")
    return volume, {"sha256": sha, "bytes": length, "offset": offset,
                    "cow_present": any(partition + suffix in cow for suffix in ("-cow", "_cow"))}


def contents(node: Any, path: str, owners: dict[int, list]) -> str:
    """Hash extent bytes in logical order, including sparse holes and short final blocks."""
    hasher = hashlib.sha256()
    bs = node.block_size
    cursor = 0
    if not node.has_extents:
        require(node.i_size == 0, f"Unsupported non-extent file {path}")
        return hasher.hexdigest()
    for extent in node.extents:
        logical = extent.ee_block * bs
        require(cursor <= logical < node.i_size, f"Bad extent on {path}")
        hasher.update(bytes(logical - cursor))
        length = min(extent.len * bs, node.i_size - logical)
        require(extent.ee_start + extent.len <= blocks(node.volume), "Outside filesystem")
        for i in range(extent.len):
            owners[extent.ee_start + i].append((path, extent.ee_block + i))
        node.volume.seek(extent.ee_start * bs)
        for start in range(0, length, 1048576):
            size = min(1048576, length - start)
            block = node.volume.read(size) if extent.is_initialized else bytes(size)
            require(len(block) == size, "Short read")
            hasher.update(block)
        cursor = logical + length
    hasher.update(bytes(node.i_size - cursor))
    return hasher.hexdigest()


def snapshot(volume: Volume) -> dict:
    """Measure content, attributes, hard links and block sharing by logical owner."""
    records = {}
    paths = defaultdict(list)
    owners = defaultdict(list)
    stack = [("/", volume.root)]
    while stack:
        path, inode = stack.pop()
        require(path not in records, f"Duplicate path {path}")
        mode = inode.i_mode.value
        kind = mode >> 12
        linux = inode.osd2.linux2
        row = {
            "mode": oct(mode), "size": inode.i_size, "links": inode.i_links_count,
            "uid": inode.i_uid | (linux.l_i_uid_high << 16),
            "gid": inode.i_gid | (linux.l_i_gid_high << 16),
            "xattrs": digest_json(sorted((name, bytes(data).hex()) for name, data in inode.xattrs)),
            "times": [(getattr(inode, "i_" + key), getattr(inode, "i_" + key + "_extra")) for key in TIMES],
        }
        aliases = paths[inode.i_no]
        if kind == 4:
            require(not aliases, "Directory cycle")
            for entry, _ in inode.opendir():
                if entry.inode and entry.name_bytes not in (b".", b".."):
                    name = entry.name_bytes.decode("utf-8")
                    stack.append((path.rstrip("/") + "/" + name, volume.inodes[entry.inode]))
        elif kind == 10:
            row["link_target_sha256"] = hashlib.sha256(inode.readlink()).hexdigest()
        elif kind == 8:
            row["sha256"] = records[aliases[0]]["sha256"] if aliases else contents(inode, path, owners)
        else:
            raise ValueError(f"Unsupported file type {path}")
        aliases.append(path)
        records[path] = row
    canonical = {}
    for aliases in paths.values():
        if len(aliases) > 1:
            for alias in aliases:
                records[alias]["hardlinks"] = sorted(aliases)
                canonical[alias] = min(aliases)
    groups = sorted(sorted((canonical.get(p, p), i) for p, i in refs)
                    for refs in owners.values() if len(refs) > 1)
    sb = volume.superblock
    flags = sb.s_feature_ro_compat
    shared = bool(getattr(flags, "value", flags) & 0x4000)
    require(not groups or shared, "Undeclared shared blocks")
    return {"entries": records, "owners": groups, "paths": len(records), "tree_sha256": digest_json(records),
            "blocks": blocks(volume), "block_size": volume.block_size,
            "free_blocks": sb.s_free_blocks_count_lo, "shared_blocks": shared,
            "shared_groups": len(groups), "shared_sha256": digest_json(groups)}


def sharing_delta(left: list, right: list, removed: set[str]) -> dict:
    """Check if dropping removed files alone explains every sharing change."""
    retained = Counter()
    files = Counter()
    dissolved = 0
    for group in left:
        kept = tuple((path, i) for path, i in group if path not in removed)
        files.update(path for path, _ in group if path in removed)
        if len(kept) > 1:
            retained[kept] += 1
        else:
            dissolved += 1
    actual = Counter(tuple(group) for group in right)
    return {
        "removed_references": dict(sorted(files.items())),
        "groups_dissolved_by_removals": dissolved,
        "missing_retained_groups": sum((retained - actual).values()),
        "unexpected_groups": sum((actual - retained).values()),
    }


def diff(left: dict, right: dict) -> dict:
    """Report every changed field, including metadata-only differences."""
    before, after = left["entries"], right["entries"]
    return {
        "sharing": sharing_delta(left["owners"], right["owners"], before.keys() - after.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "added": sorted(after.keys() - before.keys()),
        "changed": {p: sorted(k for k in before[p].keys() | after[p].keys()
                              if before[p].get(k) != after[p].get(k))
                    for p in sorted(before.keys() & after.keys()) if before[p] != after[p]},
    }


def main() -> int:
    """Audit original inputs or compare a new candidate without writing any partition."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("partition", choices=["system_b", "system_ext_b"])
    parser.add_argument("--system-base", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--check-baseline", action="store_true",
                        help="Verify the complete recorded stock-to-manual delta")
    args = parser.parse_args()
    if args.candidate and args.check_baseline:
        parser.error("Baseline checks require original stock or rebuilt SYSTEM base")
    if args.partition == "system_b":
        path, pin = args.system_base, SYSTEM_BASE_SHA
    else:
        path, pin = ROOT / "inputs/quest_pro_v74/partitions/quest_system_ext.img", STOCK_EXT
    path = args.candidate or path
    if not path:
        parser.error("Provide the independently rebuilt --system-base or --candidate")
    sha, length = stream_sha(path)
    require(bool(args.candidate) or sha == pin, "Unexpected source")
    with READBACK.open("rb") as backup, path.open("rb") as source:
        volume, anchor = reference(backup, args.partition)
        require(length == anchor["bytes"], "Partition size mismatch")
        expected = snapshot(volume)
        actual = snapshot(Volume(source))
        changes = diff(actual, expected)
        equal = actual == expected
        report = {
            "partition": args.partition, "reference": anchor, "input_sha256": sha,
            "candidate": bool(args.candidate), "matches_reference_hash": sha == anchor["sha256"],
            "matches_tree_and_sharing": equal, "diff": changes,
            "input_tree": {k: v for k, v in actual.items() if k not in ("entries", "owners")},
            "reference_tree": {k: v for k, v in expected.items() if k not in ("entries", "owners")},
        }
        if args.candidate:
            report.update(compare_bytes(source, backup, anchor))
    if args.check_baseline:
        lock = _read_json(ROOT / "tests/package_validation/system_tree_delta.lock.json")["partitions"][args.partition]
        require(all(report[key] == lock[key] for key in ("input_sha256", "reference", "input_tree",
                                                        "reference_tree", "diff")), "Baseline delta changed")
        report["baseline_verified"] = True
    print(json.dumps(report, indent=2))
    return int(bool(args.candidate) and (not equal or sha != anchor["sha256"] or not report["matches_bytes"]))


if __name__ == "__main__":
    sys.exit(main())
