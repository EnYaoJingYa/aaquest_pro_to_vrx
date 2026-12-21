"""Extract the locked Quest OTAs offline, with Quest 2 as an independent reference."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import zipfile

ROOT = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_factory_inputs as factory
from verify_factory_inputs import require, raw

LOCAL = ROOT / "reference/local"
Q2 = "quest2_v74"
Q3 = "quest3_v74"
PRO = "quest_pro_v74"
Q2_LOCK = ROOT / "manifests/quest2-reference.lock.json"
CATALOG = {**factory.QUEST, Q2: ("hollywood", "51421800165500150", "q2_51421800165500150.zip")}
META = "META-INF/com/android/metadata"
PROPS = "payload_properties.txt"
PAYLOAD = "payload.bin"
MEMBERS = (META, META + ".pb", "META-INF/com/android/otacert", "apex_info.pb",
           "care_map.pb", PROPS, PAYLOAD)
COMMON = set("abl aop boot devcfg dtbo hyp imagefv keymaster qupfw tz uefisecapp "
             "vbmeta vbmeta_system xbl xbl_config".split())
FIRMWARE = {
    Q2: COMMON | set("cmnlib cmnlib64 modem recovery vbmeta_vendor".split()),
    Q3: COMMON | set("adsp aop_config cpucp featenabler shrm uefi vendor_boot vendor_dlkm odm_dlkm".split()),
    PRO: COMMON | set("cmnlib cmnlib64 modem recovery vbmeta_vendor ovrtz".split()),
}
folder_chain = factory.folder_chain


def quest2_lock() -> dict:
    """Read research pins without changing production firmware requirements."""
    lock = json.loads(Q2_LOCK.read_bytes(), object_pairs_hook=factory.unique_fields)
    require(lock["schema"] == 1 and set(lock["quest2_partitions"]) == set(raw.DYNAMIC)
            and set(lock["originals"]) == {f"{Q2}/original/{CATALOG[Q2][2]}"}, "Wrong Quest 2 reference")
    return lock


def mkdir(path):
    """Check each existing ancestor before descending or creating its child."""
    relative_path = path.relative_to(ROOT)
    require(str(relative_path).isascii() and ".." not in relative_path.parts, "Invalid output path")
    try:
        folder_chain(path)
    except FileNotFoundError:
        if path == ROOT:
            raise
        mkdir(path.parent)
        try:
            path.mkdir()
        except FileExistsError:
            pass
        folder_chain(path)


def publish(path, blocks, size, digest=None):
    """Match existing files or publish via exclusive link from ignored scratch."""
    mkdir(path.parent)
    existing = os.path.lexists(path)
    if existing and digest is not None:
        return factory.verify_file(path, {"bytes": size, "sha256": digest}), digest
    if existing:
        factory.stamp(path)
    h = hashlib.sha256()
    total = 0
    candidate = None
    try:
        if not existing:
            mkdir(LOCAL)
            candidate = tempfile.NamedTemporaryFile(dir=LOCAL, prefix=".quest-", delete=False)
        for data in blocks:
            total += len(data)
            require(total <= size, "Oversized output")
            h.update(data)
            if candidate:
                candidate.write(data)
        require(total == size and (digest is None or digest == h.hexdigest()),
                "Output length or hash mismatch: " + path.name)
        if candidate:
            candidate.close()
            folder_chain(path.parent)
            os.link(candidate.name, path)
    finally:
        if candidate:
            candidate.close()
            os.unlink(candidate.name)
    return factory.verify_file(path, {"bytes": size, "sha256": h.hexdigest()}), h.hexdigest()


def check_members(entries):
    require(len(entries) == len(MEMBERS) and {i.orig_filename for i in entries} == set(MEMBERS),
            "Duplicate, missing or unexpected ZIP member")
    # Only UTF-8 and data descriptors are allowed. Reject DOS volume labels,
    # directories and reparse points as well as Unix special files.
    for i in entries:
        require(i.filename == i.orig_filename and not i.flag_bits & ~0x808
                and i.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and stat.S_IFMT(i.external_attr >> 16) in (0, stat.S_IFREG)
                and not i.external_attr & 0x418
                and 0 <= i.file_size <= (2 << 30 if i.filename == PAYLOAD else 65536),
                "Unsafe ZIP member")


def fields(data):
    return factory.unique_fields([line.split("=", 1) for line in data.decode("ascii").splitlines()])


def relative(path):
    return path.relative_to(ROOT).as_posix()


def unpack(group, lock, states):
    device, version, archive = CATALOG[group]
    source = factory.BLOBS / group / "original" / archive
    pin = lock["originals"][group + "/original/" + archive]
    states[source] = factory.verify_file(source, pin)
    directory = factory.BLOBS / group / "original/ota"
    rows = []
    with zipfile.ZipFile(source) as z:
        check_members(z.infolist())
        meta = fields(z.read(META))
        require((meta["pre-device"], meta["post-build-incremental"], meta["ota-type"])
                == (device, version, "AB"), "Wrong device, version or OTA type")
        props = fields(z.read(PROPS))
        require(int(props["FILE_SIZE"]) == z.getinfo(PAYLOAD).file_size, "Wrong payload size")
        for name in MEMBERS:
            path = directory / name
            size = z.getinfo(name).file_size
            expected = base64.b64decode(props["FILE_HASH"], validate=True).hex() if name == PAYLOAD else None
            with z.open(name) as stream:
                states[path], sha = publish(path, iter(lambda: stream.read(raw.CHUNK), b""), size, expected)
            rows.append({"path": relative(path), "member": name, "bytes": size, "sha256": sha})
    require(factory.stamp(source) == states[source], "OTA changed")
    print(group, "verified ZIP and", len(rows), "members", flush=True)
    return {"device": device, "incremental": version, "archive": {"path": relative(source), **pin},
            "members": rows}, props


def plan(payload, group, props):
    start, parts = factory.ota_plan(payload)
    payload.seek(0)
    header = raw.read_exact(payload, 24)
    length = struct.unpack(">4sQQI", header)[2]
    body = raw.read_exact(payload, length)
    require(24 + length == int(props["METADATA_SIZE"]) and hashlib.sha256(header + body).digest()
            == base64.b64decode(props["METADATA_HASH"], validate=True), "Bad metadata")
    # ota_plan only returns dynamic partitions. Read the remaining records from
    # the same checked full manifest and reuse ota_blocks for their operations.
    for record in raw.protobuf(body)[13]:
        part = raw.protobuf(record)
        name = part[1][0].decode("ascii")
        require(len(part[1]) == len(part[7]) == 1 and not part.get(6), "Invalid partition")
        if name not in raw.DYNAMIC:
            require(name in FIRMWARE[group] and name not in parts, "Unexpected firmware partition")
            parts[name] = part
    require(parts.keys() == FIRMWARE[group] | set(raw.DYNAMIC), "Incomplete partition inventory")
    return start, parts


def partition_pin(part):
    info = raw.protobuf(part[7][0])
    require(len(info[1]) == len(info[2]) == 1, "Ambiguous partition info")
    size, digest = info[1][0], info[2][0]
    require(0 < size <= 2 << 30 and size % 4096 == 0 and len(digest) == 32, "Bad partition info")
    return {"bytes": size, "sha256": digest.hex()}


def collect(group, lock, pins, states):
    result, props = unpack(group, lock, states)
    source = factory.BLOBS / group / "original/ota" / PAYLOAD
    rows = []
    require(factory.stamp(source) == states[source], "Payload changed before extraction")
    with source.open("rb") as payload:
        start, parts = plan(payload, group, props)
        for name in (*raw.DYNAMIC, *sorted(FIRMWARE[group])):
            part = parts[name]
            pin = partition_pin(part)
            binding = group == PRO and name in raw.DYNAMIC
            if name in raw.DYNAMIC:
                prefix = "quest" if binding else group.split("_")[0]
                filename = f"{prefix}_{name}.img"
                path = factory.BLOBS / group / "partitions" / filename
                locked = pins[group + "/partitions/" + filename] if binding else lock[prefix + "_partitions"][name]
                require(all(locked[k] == v for k, v in pin.items()), "Dynamic partition lock mismatch")
            else:
                path = factory.BLOBS / group / "partitions" / (name + ".img")
            if binding:
                states[path] = factory.verify_file(path, pin)
            else:
                blocks = factory.ota_blocks(payload, start, part, pin)
                states[path], _ = publish(path, blocks, pin["bytes"], pin["sha256"])
            rows.append({"name": name, "path": relative(path), "source": relative(source),
                         "binding_only": binding, **pin})
            if name in raw.DYNAMIC:
                print(group, "bound" if binding else "verified", name, flush=True)
            if len(rows) == len(raw.DYNAMIC):
                print(group, "five dynamic images ready", flush=True)
    print(group, len(rows), "partitions verified", flush=True)
    return dict(result, partitions=rows)


def main(quest2: bool = False) -> None:
    """Keep the base inventories unchanged when collecting the Quest 2 reference."""
    sources = (Q2_LOCK,) if quest2 else (factory.LOCK, ROOT / "manifests/local-inputs.lock.json")
    locks = {p: factory.stamp(p) for p in sources}
    lock, pins = (quest2_lock(), {}) if quest2 else (factory.factory_lock(), factory.partition_pins())
    states = {}
    groups = (Q2,) if quest2 else (Q3, PRO)
    systems = {group: collect(group, lock, pins, states) for group in groups}
    for path, before in (locks | states).items():
        require(factory.stamp(path) == before, "Changed input or output: " + relative(path))
    doc = {"schema": 1, "systems": systems}
    data = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("ascii")
    path = LOCAL / Q2 / "ota.json" if quest2 else LOCAL / "quest-ota-manifest.json"
    _, digest = publish(path, [data], len(data))
    print(relative(path), digest, len(states), "verified files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quest2", action="store_true", help="Extract only the optional Quest 2 research OTA")
    main(parser.parse_args().quest2)
