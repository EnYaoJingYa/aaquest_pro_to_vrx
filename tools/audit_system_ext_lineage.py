"""Read-only SYSTEM_EXT B history audit. No assembler or device dependencies."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "recipes/images/system_ext_b/layout.lock.json"
STEPS = (1, 2, 3, 4, *range(7, 149))
CHECKPOINTS = (84, 147, 148)
V4 = "probe_usb_v4"
BASE = "0a08731fc7317ff6b3b2c2f243cf60fe47764a35380e9c55387bbee5e588b525"
END = "offline_vrx_full_candidate_system_ext_v365_20261218"
TARGET = "ab1fcbb19d96de4d52d656e2183a2771a9d9e29e47c61896bf0d7c41d96241f4"
SIZE = 1357778944
BLOCKS = 326237

# Reviewed Python sources for the exceptional edges and writes. Read as text only.
SCRIPTS = {
    "xrcb_rom": "abd21257e65b3031b526df82ed3f51b9a26c08b0732b66ace7f6d250446fbd6e",
    "spaces_policy": "49a5f115599c7043847577cb3989f4c63c9e347af0038ba9f1a455442b4bdbe7",
    "hardware_features": "0ca267f4689ad2bcb65ea5753d1bed15bbb1b0b0f4ff1473565029e133267a22",
    "powerstate_hal": "6bc9bad182f40f9b1658e293e3a9f005b48c2edf986d2a40a8d025c3327d8f74",
    "meta_dsp_access": "9ecad405f5aa2f854f2e22e7cd3accffa771c23918f971e63ca6429454bb1352",
    "cms_v273": "ff7d81143871a77f8e3ed49a611b1fd0866ce3b0f01c84ddbf29eac7336f4adc",
    "standby": "d3accf3931aa7b4284b55089c843216642c1832ffbbab5a9cc696a6c2d4636ba",
    "no_ota": "41decfe0b0e6f3e6798bb7714ebf8e7ab2c4bbb5fe454022630301bb667ec68b",
    "full_package_v365": "4ab34e4a7e6c89e11f4fbd2aaf03f9f72a62076a4ef90c54fd6fd6668535d84e",
}
COPY_BASES = {3: 1, 4: 1, 7: 4}
FEATURES = "probe_usb_vrx_hardware_features"
FEATURES_SHA = "681442629632dcbded3f78cabf2d7de29f9269d44fa3fd2f9c5f9f0ff5fe55a9"
XRCB = "probe_usb_vrx_stock_xrcb_visible"
TRACK = "/bin/trackingservice"
IN_PLACE = {
    68: {TRACK},
    72: {"/lib64/libcmsservice-headset.so"},
    81: {TRACK, "/bin/mrsystemservice"},
    85: {"/etc/build.prop"},
}
# Count free data blocks of each superseded step-84 file at step 148.
# Index blocks are accounted for separately, after data extents in runs.
RESIDUALS = {
    (29, "/etc/init/vrx-controller-scaffold.rc"): 1,
    (40, "/etc/init/vrx-usb-diagnostic.rc"): 1,
    (63, "/bin/vrx-meta-camera-service"): 25,
    (74, "/bin/vrx-charger"): 62,
    (78, "/lib64/libmrengine.so"): 1,
    (79, "/bin/vrx-controller-scaffold"): 51,
    (80, "/etc/selinux/system_ext_sepolicy.cil"): 5,
    (82, "/lib64/libvrx_meta_camera_backend.so"): 118,
    (83, "/lib64/libvrx_meta_imu.so"): 55,
    (84, "/bin/vrx-devicecert-unavailable"): 12,
}


def require(ok, where):
    if not ok:
        raise ValueError(where)


def equal(actual, expected, where):
    if type(actual) is not type(expected) or actual != expected:
        raise ValueError(f"{where}: expected {str(expected)[:180]}, got {str(actual)[:180]}")


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key {key}")
        result[key] = value
    return result


def fields(obj, keys, where):
    require(isinstance(obj, dict), where)
    equal(set(obj), set(keys.split()), where + " fields")


def digest(value, where):
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value), where)
    return value


def lf(data):
    data = data.replace(b"\r\n", b"\n")
    require(b"\r" not in data, "lone CR in script")
    return data


@dataclass(frozen=True)
class Event:
    step: int
    kind: str
    path: str
    gid: int = 0
    mode: str = ""


@dataclass
class Stage:
    directory: Path
    record: dict
    commands: str
    events: list[Event]


def commands(step, data):
    """Parse the recorded debugfs dialect, including the metadata after each install."""
    lines = [line.split() for line in data.decode("ascii").splitlines()]
    require(lines, f"step {step} empty script")
    result = []
    pos = 0

    def take(verb, size):
        nonlocal pos
        require(pos < len(lines) and len(lines[pos]) == size and lines[pos][0] == verb,
                f"step {step} line {pos + 1}: expected {verb}")
        line = lines[pos]
        pos += 1
        return line

    while pos < len(lines):
        require(lines[pos], f"step {step} empty command")
        verb = lines[pos][0]
        _, path = take(verb, 2)
        require(re.fullmatch(r"(/[\w+.-]+)+", path) and not {".", ".."} & set(path.split("/")),
                f"step {step} invalid path {path}")
        if verb in ("rm", "rmdir"):
            result.append(Event(step, "-" if verb == "rm" else "r", path))
            continue
        if verb == "cd":
            _, source, name = take("write", 3)
            require(re.fullmatch(r"[\w+.-]+", source), f"step {step} write source")
            require("/" not in name and name not in (".", ".."), f"step {step} write destination")
            path += "/" + name
            kind = "write"
        else:
            require(verb == "mkdir", f"step {step} unknown command {verb}")
            kind = "d"
        where = f"step {step} {path}"
        attrs = {}
        for field in ("uid", "gid", "mode"):
            _, target, key, value = take("set_inode_field", 4)
            equal((target, key), (path, field), where)
            attrs[field] = value
        equal(attrs["uid"], "0", where + " uid")
        require(attrs["gid"] in ("0", "2000"), where + " gid")
        modes = ("040755",) if kind == "d" else ("0100644", "0100755")
        require(attrs["mode"] in modes, where + " mode")
        _, flag, label, target, key = take("ea_set", 5)
        equal((flag, target, key), ("-f", path, "security.selinux"), where)
        require(label.endswith(".security.selinux"), where + " xattr")
        if kind == "write":
            equal(label, source + ".security.selinux", where + " xattr source")
        result.append(Event(step, kind, path, int(attrs["gid"]), oct(int(attrs["mode"], 8))))
    return result


def evidence(directory, name):
    path = directory / name
    require(path.resolve(strict=True).parent == directory.resolve(strict=True) and not path.is_symlink(),
            f"unexpected evidence path {path}")
    return path


def receipt(root, name):
    require(name == V4 or re.fullmatch(r"(probe_usb|offline)_vrx_[a-zA-Z0-9_]+", name),
            f"unexpected history name {name}")
    dirs = [root / sub / name for sub in ("", "history/probe", "history/offline")]
    found = [d for d in dirs if (d / "build.json").is_file()]
    require(len(found) == 1, f"{name}: expected one build.json, found {len(found)}")
    directory = found[0]
    equal(directory.resolve(), directory, f"{name} redirected history")
    record = json.loads(evidence(directory, "build.json").read_bytes(), object_pairs_hook=unique)
    return directory, system_ext_record(record, name)


def system_ext_record(record, name):
    if "partitions" in record:
        record = record["partitions"]["system_ext"]
    equal(record["partition"], "system_ext_b", name + " partition")
    equal(record["image"], "system_ext.img", name + " image")
    equal(record["bytes"], SIZE, name + " bytes")
    digest(record["sha256"], name + " sha256")
    return record


def predecessor(record):
    key = "assembly_parent_sha256" if "assembly_parent_sha256" in record else "previous_sha256"
    sha = digest(record[key], key)
    if "assembly_parent_build" in record:
        ref, filename = record["assembly_parent_build"], "build.json"
    else:
        # Two receipts supply the assembly SHA alone. Check the named image against it.
        ref, filename = record["previous_image"], "system_ext.img"
    name, leaf = ref.replace("\\", "/").split("/")
    equal(leaf, filename, "parent reference")
    return name, sha


def history(root):
    """Walk from the known V365 receipt. Never choose a directory from the lock."""
    for suffix, pin in SCRIPTS.items():
        script = evidence(root, f"build_vrx_{suffix}.py")
        equal(hashlib.sha256(lf(script.read_bytes())).hexdigest(), pin, script.name)
    stages = {}
    name, sha = END, TARGET
    for step in reversed(STEPS):
        directory, record = receipt(root, name)
        equal(record["sha256"], sha, f"step {step} {name} parent link")
        filename = "debugfs.txt" if step in (37, 38) else "system_ext.debugfs.txt"
        data = lf(evidence(directory, filename).read_bytes())
        stages[step] = Stage(directory, record, hashlib.sha256(data).hexdigest(), commands(step, data))
        name, sha = predecessor(record)
        if step == 7:
            # build_vrx_powerstate_hal copies BASE. Its previous_* describes rollback.
            for fallback in ("probe_usb_vrx_powerstate_tracking_mount", "probe_usb_vrx_powerstate_sensor_socket"):
                equal(name, fallback, "step 7 rollback reference")
                _, rollback = receipt(root, name)
                equal(rollback["sha256"], sha, fallback)
                name, sha = predecessor(rollback)
            equal((name, sha), (FEATURES, FEATURES_SHA), "rollback chain to hardware features")
            name, sha = FEATURES, FEATURES_SHA
    equal((name, sha), (V4, BASE), "V4 reference")
    equal(receipt(root, V4)[1]["sha256"], BASE, "V4 build")
    equal(stages[1].directory.name, XRCB, "Spaces and hardware features copy source")
    return stages


def member_sha(record, event):
    if event.kind == "d":
        return None
    if event.step == 27:
        equal(record["changed_file"], event.path, "step 27 changed_file")
        sha = record["adapted_service_sha256"]
    else:
        files = record["changed_files"] if event.step == 23 else record["files"]
        sha = files[event.path]
    return digest(sha, f"step {event.step} {event.path} sha256")


def snapshots(stages):
    """Follow allocations separately from in-place changes to their contents."""
    live, hashes, saved = {}, {}, {}
    copy_bases = {}
    for step in STEPS:
        if step in COPY_BASES:
            origin = copy_bases[COPY_BASES[step]]
            live, hashes = origin[0].copy(), origin[1].copy()
        stage = stages[step]
        record = stage.record
        edits = IN_PLACE.get(step, set())
        touched = {event.path for event in stage.events}
        if "changed_paths" in record and step != 27:  # 27 inherits an older list
            equal(set(record["changed_paths"]) - touched, edits, f"step {step} in-place changes")
        for path in edits:
            require(path not in touched, f"step {step} duplicate in-place edit {path}")
            hashes[path] = digest(record["files"][path], f"step {step} {path}")
        for event in stage.events:
            path = event.path
            if event.kind in ("-", "r"):
                live.pop(path, None)
                hashes.pop(path, None)
            else:
                require(path not in live, f"step {step} duplicate install {path}")
                live[path] = event
                hashes[path] = member_sha(record, event)
        if step in COPY_BASES.values():
            copy_bases[step] = live.copy(), hashes.copy()
        if step in CHECKPOINTS:
            saved[step] = live.copy(), hashes.copy()
    return saved


def classify(stages, saved):
    """Derive the operation spelling and the exact closed set of members."""
    first, final = saved[84][0], saved[148][0]
    operations, members = {}, {}
    for step in STEPS:
        stage = stages[step]
        operations[step] = []
        for event in stage.events:
            path = event.path
            code = event.kind
            if code == "write":
                if final.get(path) == event:
                    code = "+"
                elif (step, path) in RESIDUALS:
                    equal(first.get(path), event, f"step {step} retained file {path}")
                    match = re.search(r"_v([0-9]{3})$", stage.directory.name)
                    require(match, f"step {step} version")
                    code = "V" + match[1]
                else:
                    code = "~"
            operations[step].append(code + path)
            if code in ("d", "+") or code.startswith("V"):
                key = code if code.startswith("V") else path
                require(key not in members, f"duplicate member {key}")
                members[key] = event
    equal({(e.step, e.path) for k, e in members.items() if k.startswith("V")},
          set(RESIDUALS), "old file identities")
    return operations, members


def blocks(runs):
    return {block for start, count in runs for block in range(start, start + count)}


def check_member(m, event, sha, where):
    keys = "mtime gid mode label inode runs"
    fields(m, keys if event.kind == "d" else keys + " sha256", where)
    if sha is not None:
        equal(m["sha256"], sha, where + " sha256")
    equal(m["mode"], event.mode, where + " mode")
    equal(m["gid"], event.gid, where + " gid")
    require(re.fullmatch("[a-z][a-z0-9_]{0,47}", m["label"]), where + " label")
    require(type(m["inode"]) is int and 1 <= m["inode"] <= 1280, where + " inode")
    require(type(m["mtime"]) is int and 0 < m["mtime"] <= 0xffffffff, where + " mtime")
    runs = m["runs"]
    require(isinstance(runs, list) and 1 <= len(runs) <= 32, where + " runs")
    for run in runs:
        require(isinstance(run, list) and len(run) == 2 and all(type(x) is int and x > 0 for x in run)
                and sum(run) <= BLOCKS, where + " invalid physical run")
    require(sum(n for _, n in runs) == len(blocks(runs)), where + " overlapping runs")


def audit(lock, stages):
    fields(lock, "schema base first_image second_image last_time last_kbytes lib64_expand inplace history members",
           "lock")
    for key, value in {"schema": 1, "base": BASE, "first_image": 84, "second_image": 147,
                       "last_time": 1797529021, "last_kbytes": 234265, "lib64_expand": 326062}.items():
        equal(lock[key], value, key)
    saved = snapshots(stages)
    operations, members = classify(stages, saved)
    rows = lock["history"]
    require(isinstance(rows, list) and len(rows) == len(STEPS), "history length")
    for step, row in zip(STEPS, rows):
        stage = stages[step]
        where = f"step {step}"
        fields(row, "step name image commands operations", where)
        equal(row["step"], step, where + " order")
        equal(row["name"], stage.directory.name, where + " name")
        equal(row["image"], stage.record["sha256"], where + " image")
        equal(row["commands"], stage.commands, where + " debugfs LF SHA")
        ops = row["operations"]
        require(isinstance(ops, list), where + " operations")
        equal(len(ops), len(operations[step]), where + " operation count")
        for n, (actual, expected) in enumerate(zip(ops, operations[step]), 1):
            equal(actual, expected, f"{where} operation {n}")
    require(isinstance(lock["members"], dict), "members")
    equal(set(lock["members"]), set(members), "member keys")
    final, hashes = saved[148]
    inplace = {p: h for p, h in hashes.items() if p not in final}
    equal(lock["inplace"], inplace, "inplace")
    for key, event in members.items():
        sha = saved[84 if key.startswith("V") else 148][1][event.path]
        m = lock["members"][key]
        check_member(m, event, sha, key)
        require(m["mtime"] <= lock["last_time"], key + " future mtime")
    for step, (live, hashes) in saved.items():
        used, inodes = {lock["lib64_expand"]}, set()
        for path, sha in hashes.items():
            files = stages[step].record["files"]
            if path in files:
                equal(files[path], sha, f"step {step} receipt {path}")
        for key, event in members.items():
            if live.get(event.path) != event:
                continue
            m = lock["members"][key]
            allocation = blocks(m["runs"])
            require(used.isdisjoint(allocation) and m["inode"] not in inodes,
                    f"step {step} allocation collision {key}")
            used.update(allocation)
            inodes.add(m["inode"])
    return saved, members


def stream_sha(stream):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        h.update(chunk)
    return h.hexdigest()


class Allocation:
    def __init__(self, volume):
        sb = volume.superblock
        equal(volume.block_size, 4096, "block size")
        equal(sb.s_blocks_count_lo, BLOCKS, "block count")
        equal(sb.s_first_data_block, 0, "first data block")
        self.per_group = sb.s_blocks_per_group
        self.maps = [volume.block_read(d.bg_block_bitmap) for d in volume.group_descriptors]

    def free(self, block):
        group, bit = divmod(block, self.per_group)
        return not (self.maps[group][bit // 8] & (1 << (bit % 8)))


def physical_runs(node):
    require(node.has_extents and all(e.is_initialized for e in node.extents), "expected initialized extents")
    data = [[e.ee_start, e.ee_len] for e in node.extents]
    indices = [[idx.ei_leaf, 1] for idx in node.indices]
    return data, indices


def inode_lookup(volume):
    """Index each visited directory once, including directories with many libraries."""
    directories = {}

    def lookup(path):
        node = volume.root
        for part in path[1:].split("/"):
            if node.i_no not in directories:
                directories[node.i_no] = {entry.name_bytes: entry.inode for entry, _ in node.opendir()}
            number = directories[node.i_no].get(part.encode("ascii"))
            if not number:
                raise FileNotFoundError(path)
            node = volume.inodes[number]
        return node

    return lookup


def check_inode(node, m, where):
    linux = node.osd2.linux2
    equal(node.i_uid | (linux.l_i_uid_high << 16), 0, where + " uid")
    equal(node.i_gid | (linux.l_i_gid_high << 16), m["gid"], where + " gid")
    equal(oct(node.i_mode.value), m["mode"], where + " mode")
    equal(node.i_no, m["inode"], where + " inode")
    equal(node.i_mtime, m["mtime"], where + " mtime")
    labels = dict(node.xattrs)
    equal(bytes(labels["security.selinux"]), f"u:object_r:{m['label']}:s0\0".encode(), where + " SELinux")


def check_residue(old, final, free, event, data, indices):
    """Verify both the bitmap and the bytes for residual data and extent tree blocks."""
    remaining = {b for b in blocks(data) if free(b)}
    tree = {b for b in blocks(indices) if free(b)}
    where = f"step {event.step} {event.path}"
    equal(len(remaining), RESIDUALS.get((event.step, event.path), 0), where + " residual data")
    equal(len(tree), int(event.step in (79, 80) and bool(remaining)), where + " residual index")
    for block in remaining | tree:
        require(old.block_read(block) == final.block_read(block), f"{where} free block {block} changed")
    return len(remaining), len(tree)


def check_layout(lock, stages, saved, members, hash_members=False, hash_images=False):
    sys.path.insert(0, str(ROOT / "toolchain/local/python-ext4"))
    from ext4 import Volume

    totals = Counter()
    keys = {event: key for key, event in members.items()}
    times = {84: (1797171461, 154373), 147: (1797527145, 233333),
             148: (lock["last_time"], lock["last_kbytes"])}
    with ExitStack() as stack:
        volumes = {}
        for step in CHECKPOINTS:
            stage = stages[step]
            path = evidence(stage.directory, stage.record["image"])
            equal(path.stat().st_size, SIZE, f"step {step} image size")
            f = stack.enter_context(path.open("rb"))
            if hash_images:
                equal(stream_sha(f), stage.record["sha256"], f"step {step} whole image")
                f.seek(0)
            volumes[step] = Volume(f)
        final = volumes[148]
        end_map = Allocation(final)
        for step, volume in volumes.items():
            bitmap = Allocation(volume)
            sb = volume.superblock
            equal((sb.s_wtime, sb.s_kbytes_written), times[step], f"step {step} superblock")
            lookup = inode_lookup(volume)
            lib = lookup("/lib64")
            equal(physical_runs(lib)[0][-1], [lock["lib64_expand"], 1], f"step {step} /lib64")
            require(not bitmap.free(lock["lib64_expand"]), f"step {step} /lib64 bitmap")
            live, hashes = saved[step]
            for path, sha in hashes.items():
                where = f"step {step} {path}"
                node = lookup(path)
                data, indices = physical_runs(node)
                require(not any(bitmap.free(b) for b in blocks(data + indices)), where + " bitmap")
                if hash_members and sha is not None:
                    equal(stream_sha(node.open()), sha, where + " content SHA")
                    totals["member_hashes"] += 1
                if path not in live:  # in-place on a factory inode
                    continue
                event = live[path]
                if event.step == step:
                    equal(node.i_mtime, sb.s_wtime, where + " write time")
                if event in keys:
                    m = lock["members"][keys[event]]
                    equal(data + indices, m["runs"], where + " runs")
                    check_inode(node, m, where)
                    totals["locked_inode_checks"] += 1
                if event != saved[148][0].get(path):
                    n, t = check_residue(volume, final, end_map.free, event, data, indices)
                    totals["free_data_blocks"] += n
                    totals["free_index_blocks"] += t
            # Steps 2 and 3 are absent from the image copied at 4.
            removed = {e.path for s in STEPS if s <= step and s not in (2, 3)
                       for e in stages[s].events if e.kind in ("-", "r")}
            for path in removed - live.keys():
                try:
                    lookup(path)
                except FileNotFoundError:
                    continue
                raise ValueError(f"step {step} still present: {path}")
    return dict(totals)


def report(lock, stages, details):
    counts = Counter(op[0] for row in lock["history"] for op in row["operations"])
    result = {
        "stages": len(stages), "operations": dict(counts), "members": len(lock["members"]),
        "lock_metadata_only": True, "reviewed_scripts": len(SCRIPTS),
        "inplace": len(lock["inplace"]), "copy_sources": COPY_BASES, "image_checks": [],
        "whole_image_hashes": False,
    }
    if details:
        rows = []
        for step in STEPS:
            stage = stages[step]
            parent, sha = predecessor(stage.record)
            source = stages[COPY_BASES[step]] if step in COPY_BASES else None
            rows.append({"step": step, "name": stage.directory.name, "sha256": stage.record["sha256"],
                         "receipt_parent": parent, "receipt_parent_sha256": sha,
                         "copy_parent": source.directory.name if source else parent,
                         "copy_parent_sha256": source.record["sha256"] if source else sha,
                         "debugfs_lf_sha256": stage.commands})
        result["history"] = rows
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", action="store_true", help="include each verified link in stdout JSON")
    parser.add_argument("--check-layout", action="store_true", help="read historical 84/147/148 metadata and residue")
    parser.add_argument("--hash-members", action="store_true", help="also hash checkpoint member contents")
    parser.add_argument("--hash-images", action="store_true", help="also stream all three complete historical images")
    args = parser.parse_args()
    try:
        lock = json.loads(LOCK.read_bytes(), object_pairs_hook=unique)
        stages = history(ROOT.parent)
        saved, members = audit(lock, stages)
        result = report(lock, stages, args.details)
        if args.check_layout or args.hash_members or args.hash_images:
            result["layout"] = check_layout(lock, stages, saved, members, args.hash_members, args.hash_images)
            result["image_checks"] = CHECKPOINTS
            result["whole_image_hashes"] = args.hash_images
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError, ImportError) as exc:
        print(f"SYSTEM_EXT history audit failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
