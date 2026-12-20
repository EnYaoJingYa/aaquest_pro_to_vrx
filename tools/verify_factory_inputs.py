"""Check the three original firmware sets, without historical builds or device access.

The two Quest OTAs are read in place. The five Quest Pro and five VRX images
consumed by recipes can be restored from these originals without a staging tree.
"""
from __future__ import annotations

import argparse
import bz2
from contextlib import contextmanager
import hashlib
import json
import lzma
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
BLOBS = ROOT / "inputs"
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "src/odm/xr_apex")]
import stage_xr_inputs as raw
import stage_vrx_stock_partitions as stock

LOCK = ROOT / "manifests/factory-systems.lock.json"
QUEST = {
    "quest3_v74": ("eureka", "50709660195100510", "q3_50709660195100510.zip"),
    "quest_pro_v74": ("seacliff", "50658080129300330", "QPro_50658080129300330.zip"),
}
SUPER = "vrx_1154/partitions/super.img"
PERSIST = "device/vrx_1154/vrx_persist.img"
APEX = "dependencies/android_12l_gsi/gsi_vndk_v30.apex"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def stamp(path):
    stock.stock._folder_chain(path.parent)
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1
            and not getattr(s, "st_file_attributes", 0) & 0x441400, "Not a standalone local file: " + path.name)
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def verify_file(path, pin):
    before = stamp(path)
    require(before[2] == pin["bytes"] and raw.sha256(path) == pin["sha256"] and stamp(path) == before,
            "Factory input size, hash or identity mismatch: " + path.name)
    return before


def unique_fields(pairs):
    fields = dict(pairs)
    require(len(pairs) == len(fields), "Duplicate JSON fields")
    return fields


def factory_lock():
    doc = json.loads(LOCK.read_text("utf-8"), object_pairs_hook=unique_fields)
    require(doc["schema"] == 1 and doc["vrx_readback"] == stock.stock.STOCK_ID,
            "Unknown original VRX source")
    paths = {SUPER, PERSIST} | {group + "/original/" + v[2] for group, v in QUEST.items()}
    require(set(doc["originals"]) == paths and set(doc["quest3_partitions"]) == set(raw.DYNAMIC),
            "Unexpected firmware inventory")
    require(doc["approved_apex"] == {
        "path": APEX, "bytes": 114774647,
        "sha256": "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a",
    }, "Only the approved original VNDK 30 APEX is permitted")
    return doc


def partition_pins():
    source = ROOT / "manifests/local-inputs.lock.json"
    rows = json.loads(source.read_text("utf-8"), object_pairs_hook=unique_fields)["items"]
    return checked_partitions(rows)


def checked_partitions(rows):
    entries = [r for r in rows if r["path"].startswith("inputs/")]
    pins = {r["path"].removeprefix("inputs/"): r for r in entries}
    require(len(pins) == len(entries), "Duplicate partition pin")
    expected = {f"quest_pro_v74/partitions/quest_{name}.img" for name in raw.DYNAMIC}
    expected |= {f"vrx_1154/partitions/vrx_{name}_b.img" for name in raw.DYNAMIC}
    require(pins.keys() == expected, "Expected exactly ten original working partitions")
    return pins


def ota_plan(payload):
    magic, version, length, sig = struct.unpack(">4sQQI", raw.read_exact(payload, 24))
    require(magic == b"CrAU" and version == 2 and 0 < length < 4 << 20, "Unexpected OTA header")
    manifest = raw.protobuf(raw.read_exact(payload, length))
    require(manifest.get(12, [0]) == [0] and manifest.get(3, [4096]) == [4096], "Expected full 4K OTA")
    start = payload.tell() + sig
    parts = {}
    for blob in manifest[13]:
        part = raw.protobuf(blob)
        name = part[1][0].decode("ascii")
        if name in raw.DYNAMIC:
            require(name not in parts and not part.get(6), "Duplicate or incremental partition")
            parts[name] = part
    require(set(parts) == set(raw.DYNAMIC), "Incomplete OTA set")
    return start, parts


def ota_blocks(payload, start, part, pin):
    """The two pinned full OTAs use contiguous single-extent operations only."""
    info = raw.protobuf(part[7][0])
    require(info[1] == [pin["bytes"]] and info[2] == [bytes.fromhex(pin["sha256"])],
            "OTA partition pin mismatch")
    cursor = 0
    codecs = {0: bytes, 1: bz2.decompress, 8: lzma.decompress}
    for record in part[8]:
        op = raw.protobuf(record)
        kind = op[1][0]
        require(kind in codecs and not op.get(4) and len(op[6]) == 1, "Unsupported OTA operation")
        extent = raw.protobuf(op[6][0])
        count = extent[2][0] * 4096
        require(extent[1][0] * 4096 == cursor and 0 < count <= 2 << 20 and cursor + count <= pin["bytes"],
                "Gap, overlap or out-of-range OTA operation")
        payload.seek(start + op.get(2, [0])[0])
        data = raw.read_exact(payload, op[3][0])
        require(hashlib.sha256(data).digest() == op[8][0], "Bad OTA operation digest")
        decoded = codecs[kind](data)
        require(len(decoded) == count, "Incorrect OTA output length")
        cursor += count
        yield decoded
    require(cursor == pin["bytes"], "Incomplete OTA output")


def vrx_blocks(source, part):
    for pos, length in part["extents"]:
        if pos is not None:
            source.seek(pos)
        while length:
            n = min(length, raw.CHUNK)
            yield bytes(n) if pos is None else raw.read_exact(source, n)
            length -= n


@contextmanager
def publish_missing(path):
    """Publish only verified bytes. Existing files are never replaced."""
    if path is None:
        yield None
        return
    stock.stock._folder_chain(path.parent)
    scratch = ROOT / "out"
    scratch.mkdir(exist_ok=True)
    stock.stock._folder_chain(scratch)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="factory-") as tmp:
        candidate = Path(tmp) / "source"
        with candidate.open("xb") as output:
            yield output
        # Create a name exclusively. The temporary link is removed on leaving this block.
        os.link(candidate, path)


def check_blocks(blocks, pin, dest=None):
    size = 0
    h = hashlib.sha256()
    with publish_missing(dest) as output:
        for data in blocks:
            size += len(data)
            require(size <= pin["bytes"], "Excess partition data")
            h.update(data)
            if output:
                output.write(data)
        require(size == pin["bytes"] and h.hexdigest() == pin["sha256"], "Reconstructed partition mismatch")
    if dest is not None:
        verify_file(dest, pin)


def link_inputs(restore=False):
    """Prove the five link-only dependencies against the expanded original Lenovo VNDK."""
    sys.path.insert(0, str(ROOT / "toolchain/local/python-ext4"))
    from ext4 import Volume

    source = ROOT / "src/system_ext/controller-local-toolchain-lock.json"
    links = json.loads(source.read_text("utf-8"))["vndk"]
    require(links["root"] == "toolchain/local/controller-vndk30-link"
            and set(links["files"]) == {"libbase.so", "libc++.so", "libhidlbase.so", "libutils.so", "libcutils.so"},
            "Unknown VNDK staging layout")
    folder = ROOT / links["root"]
    stock.stock._folder_chain(folder.parent)
    if restore:
        folder.mkdir(exist_ok=True)
    stock.stock._folder_chain(folder)
    restored = []
    with (BLOBS / "vrx_1154/partitions/vrx_system_ext_b.img").open("rb") as stream:
        vol = Volume(stream)
        for name, pin in links["files"].items():
            member = vol.inode_at("/apex/com.android.vndk.v30/lib64/" + name)
            data = member.open().read()
            require(hashlib.sha256(data).hexdigest() == pin, "Unexpected VRX linker input: " + name)
            path = folder / name
            if restore and not os.path.lexists(path):
                with publish_missing(path) as output:
                    output.write(data)
                restored.append(name)
            verify_file(path, {"bytes": len(data), "sha256": pin})
    return restored


def verify(restore=False):
    lock = factory_lock()
    verify_file(BLOBS / APEX, lock["approved_apex"])
    pins = partition_pins()
    # Authenticate every input before any recovery. Keep the identity of the
    # checked files so no later stage can silently switch to a different source.
    original = {name: verify_file(BLOBS / name, pin) for name, pin in lock["originals"].items()}
    items = stock.manifest_inventory()
    require(len(items) == len({r.label for r in items}) == 20, "Wrong number of stock partitions")
    for item in items:
        verify_file((BLOBS / SUPER).parent / (item.label + ".img"), {"bytes": item.size, "sha256": item.sha256})
    missing = set()
    for name, pin in pins.items():
        path = BLOBS / name
        if restore and not os.path.lexists(path):
            missing.add(name)
        else:
            verify_file(path, pin)
    print("Checked existing original partitions", flush=True)
    for group, (device, version, archive) in QUEST.items():
        name = group + "/original/" + archive
        path = BLOBS / name
        before = original[name]
        require(stamp(path) == before, "OTA changed before extraction")
        with ZipFile(path) as z:
            fields = dict(line.split("=", 1) for line in z.read("META-INF/com/android/metadata").decode().splitlines())
            require(fields["pre-device"] == device and fields["post-build-incremental"] == version,
                    "Unexpected OTA product or version")
            with z.open("payload.bin") as payload:
                start, parts = ota_plan(payload)
                for key, part in parts.items():
                    relative = f"{group}/partitions/quest_{key}.img"
                    pin = lock["quest3_partitions"][key] if group == "quest3_v74" else pins[relative]
                    dest = BLOBS / relative if relative in missing else None
                    check_blocks(ota_blocks(payload, start, part, pin), pin, dest)
                    print("Verified", group, key, flush=True)
        require(stamp(path) == before, "OTA changed during verification")
    path = BLOBS / SUPER
    before = original[SUPER]
    require(stamp(path) == before, "Factory super changed before extraction")
    with path.open("rb") as source:
        layout = raw.read_layout(source, 1, before[2])
        for key in raw.DYNAMIC:
            part = layout["partitions"][key + "_b"]
            name = f"vrx_1154/partitions/vrx_{key}_b.img"
            require(part["bytes"] == pins[name]["bytes"], "VRX B slot length mismatch")
            check_blocks(vrx_blocks(source, part), pins[name], BLOBS / name if name in missing else None)
            print("Verified vrx_1154", key, flush=True)
    require(stamp(path) == before, "Factory super changed during verification")
    require(all(stamp(BLOBS / name) == state for name, state in original.items()), "Original input changed")
    restored_links = link_inputs(restore)
    return {"status": "factory_sources_verified", "ota_devices": list(QUEST), "vrx": lock["vrx_readback"],
            "partitions_checked": 15, "restored": sorted(missing), "vrx_standalone": len(items),
            "vrx_vndk_link_members": 5, "restored_link_members": restored_links,
            "device_access": False, "scope": "three firmware sets plus one approved Google APEX",
            "approved_apex": APEX, "complete_build_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore-missing", action="store_true",
                        help="Restore missing Quest Pro/VRX partitions and VRX link files, never replace any file.")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.restore_missing)))
        return 0
    except (OSError, ValueError, KeyError, IndexError, BadZipFile, lzma.LZMAError, struct.error) as exc:
        print(json.dumps({"status": "factory_verification_failed", "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
