"""Verify or restore the original Quest 2, Quest Pro, Quest 3 and S1154 inputs offline."""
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
sys.path.insert(0, str(ROOT / "tools"))
import partition_formats as raw

STOCK_ID = "GeekFlashTool_Readback_20261116195558772"
LOCK = ROOT / "manifests/factory-systems.lock.json"
QUEST = {
    "quest3_v74": ("eureka", "50709660195100510", "q3_50709660195100510.zip"),
    "quest_pro_v74": ("seacliff", "50658080129300330", "QPro_50658080129300330.zip"),
}
Q2 = "quest2_v74"
CATALOG = {**QUEST, Q2: ("hollywood", "51421800165500150", "q2_51421800165500150.zip")}
Q2_LOCK = ROOT / "manifests/quest2-reference.lock.json"
SUPER = "vrx_1154/partitions/super.img"
PERSIST = "device/vrx_1154/vrx_persist.img"
APEX = "dependencies/android_12l_gsi/gsi_vndk_v30.apex"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def folder_chain(path):
    for folder in (*reversed(path.parents), path):
        info = folder.lstat()
        require(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x441400,
                "Not a local directory: " + folder.name)


def stamp(path):
    folder_chain(path.parent)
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
    require(doc["schema"] == 1 and doc["vrx_readback"] == STOCK_ID,
            "Unknown original VRX source")
    paths = {SUPER, PERSIST} | {group + "/original/" + v[2] for group, v in QUEST.items()}
    require(set(doc["originals"]) == paths and set(doc["quest3_partitions"]) == set(raw.DYNAMIC),
            "Unexpected firmware inventory")
    require(doc["approved_apex"] == {
        "path": APEX, "bytes": 114774647,
        "sha256": "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a",
    }, "Only the approved original VNDK 30 APEX is permitted")
    return doc


def quest2_lock() -> dict:
    """Keep reference provenance separate from the original factory inventory."""
    lock = json.loads(Q2_LOCK.read_bytes(), object_pairs_hook=unique_fields)
    require(lock["schema"] == 1 and set(lock["quest2_partitions"]) == set(raw.DYNAMIC)
            and set(lock["originals"]) == {f"{Q2}/original/{CATALOG[Q2][2]}"}, "Wrong Quest 2 reference")
    return lock


def quest_partition(group, name):
    prefix = {"quest_pro_v74": "quest", "quest3_v74": "quest3", Q2: "quest2"}[group]
    return f"{group}/partitions/{prefix}_{name}.img"


def all_pins():
    base, reference = factory_lock(), quest2_lock()
    pins = partition_pins()
    for group, entries in ((Q2, reference["quest2_partitions"]), ("quest3_v74", base["quest3_partitions"])):
        for name, pin in entries.items():
            pins[quest_partition(group, name)] = pin
    return pins, base["originals"] | reference["originals"], base["approved_apex"]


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
    """The pinned full OTAs use contiguous single-extent operations only."""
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
    folder_chain(path.parent)
    scratch = ROOT / "out"
    scratch.mkdir(exist_ok=True)
    folder_chain(scratch)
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


def stock_firmware():
    source = ROOT / "manifests/local-inputs.lock.json"
    items = json.loads(source.read_bytes(), object_pairs_hook=unique_fields)["vrx_1154_firmware"]
    names = ("boot", "recovery", "dtbo", "dsp", "bluetooth", "aop", "qupfw", "modem", "vm-linux", "vm-system")
    require(set(items) == {f"{name}_{slot}" for name in names for slot in "ab"}, "Unexpected S1154 firmware set")
    return items


def verify(restore=False):
    pins, originals, apex = all_pins()
    verify_file(BLOBS / APEX, apex)
    # Authenticate every input before any recovery. Keep the identity of the
    # checked files so no later stage can silently switch to a different source.
    original = {name: verify_file(BLOBS / name, pin) for name, pin in originals.items()}
    items = stock_firmware()
    for label, pin in items.items():
        verify_file((BLOBS / SUPER).parent / (label + ".img"), pin)
    missing = set()
    for name, pin in pins.items():
        path = BLOBS / name
        if restore and not os.path.lexists(path):
            missing.add(name)
        else:
            verify_file(path, pin)
    print("Checked existing original partitions", flush=True)
    for group, (device, version, archive) in CATALOG.items():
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
                    relative = quest_partition(group, key)
                    pin = pins[relative]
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
    return {"status": "factory_sources_verified", "ota_devices": list(CATALOG), "vrx": STOCK_ID,
            "partitions_checked": len(pins), "restored": sorted(missing), "vrx_standalone": len(items),
            "device_access": False, "scope": "four firmware sets plus one approved Google APEX",
            "approved_apex": APEX, "complete_build_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore-missing", action="store_true",
                        help="Restore missing Quest and VRX partitions, never replace any file.")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.restore_missing)))
        return 0
    except (OSError, ValueError, KeyError, IndexError, BadZipFile, lzma.LZMAError, struct.error) as exc:
        print(json.dumps({"status": "factory_verification_failed", "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
