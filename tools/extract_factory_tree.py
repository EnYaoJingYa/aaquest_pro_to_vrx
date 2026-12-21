"""Expose regular files from authenticated stock ext4 partitions and XR payloads.

No mounting, device access or host symlinks. Linux metadata and symlink targets
stay in the per-partition inventory. Never use the resulting trees for assembly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Iterator
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "toolchain/local/python-ext4")]
import materialize_quest_ota as ota
import verify_factory_inputs as factory
from ext4 import Volume
from reference_files import DEVICES, LOCAL, component, directory, materialize, require

PARTITIONS = factory.raw.DYNAMIC
DLKM = ("odm_dlkm", "vendor_dlkm")


def original(group: str, part: str) -> tuple[Path, dict]:
    """Bind a device name to one fixed set of partition pins."""
    if group == "quest3_v74" and part in DLKM:
        return ROOT / "inputs" / group / "partitions" / (part + ".img"), factory.factory_lock()["quest3_dlkm"][part]
    if group == "vrx_1188":
        require(part in PARTITIONS, "Unknown S1188 partition")
        name = f"vrx_{part}_a.img"
        pin = json.loads((LOCAL / group / "partitions.json").read_bytes())[name]
        return ROOT / "inputs" / group / "partitions" / name, pin
    require(group in DEVICES and part in PARTITIONS, "Unknown stock selection")
    if group == ota.Q2:
        return (factory.BLOBS / group / "partitions" / f"quest2_{part}.img",
                ota.quest2_lock()["quest2_partitions"][part])
    if group == "quest3_v74":
        return (factory.BLOBS / group / "partitions" / f"quest3_{part}.img",
                factory.factory_lock()["quest3_partitions"][part])
    name = f"vrx_{part}_b.img" if group == "vrx_1154" else f"quest_{part}.img"
    rel = f"{group}/partitions/{name}"
    return factory.BLOBS / rel, factory.partition_pins()[rel]


def zeroes(count: int) -> Iterator[bytes]:
    while count:
        n = min(count, 1 << 20)
        yield bytes(n)
        count -= n


def file_blocks(node: Any, limit: int) -> Iterator[bytes]:
    """Preserve holes, shared data, uninitialized extents and partial last blocks."""
    size = node.i_size
    require(0 <= size <= limit, "Bad file length")
    if not size:
        return
    require(node.has_extents, "Unsupported non-extent regular file")
    cursor = 0
    for extent in node.extents:
        position = extent.ee_block * node.block_size
        address = extent.ee_start * node.block_size
        allocated = extent.len * node.block_size
        require(cursor <= position < size and 0 < allocated and address + allocated <= limit, "Invalid extent")
        yield from zeroes(position - cursor)
        length = min(allocated, size - position)
        if extent.is_initialized:
            node.volume.seek(address)
            for start in range(0, length, 1 << 20):
                yield factory.raw.read_exact(node.volume, min(1 << 20, length - start))
        else:
            yield from zeroes(length)
        cursor = position + length
    yield from zeroes(size - cursor)


def metadata(node: Any) -> dict:
    linux = node.osd2.linux2
    return {
        "inode": node.i_no, "mode": oct(node.i_mode.value), "links": node.i_links_count,
        "uid": node.i_uid | (linux.l_i_uid_high << 16), "gid": node.i_gid | (linux.l_i_gid_high << 16),
        "size": node.i_size, "mtime": node.i_mtime,
        "xattr_hex": {name: bytes(value).hex() for name, value in sorted(node.xattrs)},
    }


def xr_payload(group: str, verify: bool) -> tuple[Path, dict]:
    """Open the Quest XR APEX only after binding it to the stock ODM tree."""
    require(group in ota.CATALOG, "XR payload requires Quest ODM")
    base = LOCAL / group
    directory(base / "inventory", create=False)
    inventory = json.loads((base / "inventory/odm.json").read_bytes())
    _, pin = original(group, "odm")
    require(inventory["image_sha256"] == pin["sha256"] and inventory["device"] == group,
            "Wrong ODM inventory")
    (item,) = [r for r in inventory["entries"] if r["path"] == "/apex/com.meta.xr.apex"]
    archive = ROOT / "inputs" / group / "filesystem/odm/apex/com.meta.xr.apex"
    before = factory.verify_file(archive, {"sha256": item["sha256"], "bytes": item["size"]})
    dest = ROOT / "inputs" / group / "partitions/apex/com.meta.xr/apex_payload.img"
    directory(dest.parent, create=not verify)
    with ZipFile(archive) as package:
        (payload,) = [entry for entry in package.infolist() if entry.filename == dest.name]
        require(0 < payload.file_size <= 256 << 20, "Invalid XR APEX payload length")
        with package.open(payload) as source:
            sha = materialize(dest, iter(lambda: source.read(1 << 20), b""), payload.file_size, verify=verify)
    require(factory.stamp(archive) == before, "XR APEX changed")
    return dest, {"sha256": sha, "bytes": payload.file_size}


def extract(group: str, part: str, verify: bool = False) -> dict:
    path, pin = xr_payload(group, verify) if part == "com.meta.xr" else original(group, part)
    before = factory.verify_file(path, pin)
    base = LOCAL / group
    dest = ROOT / "inputs" / group / "filesystem" / part
    index = base / "inventory" / (part + ".json")
    directory(dest, create=not verify)
    directory(index.parent, create=not verify)
    stats = {"files": 0, "bytes": 0, "directories": 0, "symlinks": 0, "renamed": 0}
    rows = []
    visited = set()
    with path.open("rb") as stream:
        volume = Volume(stream)
        sb = volume.superblock
        limit = (sb.s_blocks_count_lo | sb.s_blocks_count_hi << 32) * volume.block_size
        require(0 < limit <= pin["bytes"], "Filesystem larger than stock partition")
        stack = [(volume.root, "", Path())]
        while stack:
            node, logical, local = stack.pop()
            row = metadata(node)
            row["path"] = logical or "/"
            row["local"] = local.as_posix()
            rows.append(row)
            kind = node.i_mode.value >> 12
            if kind == 4:
                require(node.i_no not in visited, "Directory cycle")
                visited.add(node.i_no)
                directory(dest / local, create=not verify)
                row["type"] = "dir"
                stats["directories"] += 1
                entries = sorted((e.name_bytes.decode("utf-8"), e.inode) for e, _ in node.opendir()
                                 if e.inode and e.name_bytes not in (b".", b".."))
                seen = set()
                for name, number in entries:
                    safe = component(name, seen)
                    stats["renamed"] += int(name != safe)
                    stack.append((volume.inodes[number], logical + "/" + name, local / safe))
            elif kind == 10:
                row["type"] = "symlink"
                row["target"] = node.readlink().decode("utf-8")
                row["local"] = None
                stats["symlinks"] += 1
            elif kind == 8:
                row["type"] = "file"
                row["sha256"] = materialize(dest / local, file_blocks(node, limit), node.i_size, verify=verify)
                stats["files"] += 1
                stats["bytes"] += node.i_size
            else:
                raise ValueError(f"Unsupported type at {logical}")
    require(factory.stamp(path) == before, "Input changed during extraction")
    report = {"schema": 1, "device": group, "partition": part, "image": path.relative_to(ROOT).as_posix(),
              "image_sha256": pin["sha256"], "image_bytes": pin["bytes"], **stats}
    doc = report | {"entries": sorted(rows, key=lambda x: x["path"])}
    data = (json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    report["inventory_sha256"] = materialize(index, [data], len(data), verify=verify)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", nargs="+", choices=(*DEVICES, "vrx_1188"), default=DEVICES)
    parser.add_argument("--partition", nargs="+", choices=(*PARTITIONS, *DLKM, "com.meta.xr"), default=PARTITIONS)
    parser.add_argument("--verify", action="store_true", help="Only compare existing files and inventories")
    args = parser.parse_args()
    for group in args.device:
        for part in args.partition:
            print(json.dumps(extract(group, part, args.verify)), flush=True)


if __name__ == "__main__":
    main()
