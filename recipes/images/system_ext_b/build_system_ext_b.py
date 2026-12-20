"""Offline SYSTEM_EXT_B writer using source members and a verified allocation plan."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import sys
import tempfile
from datetime import datetime, timezone
from hashlib import sha256
from itertools import groupby
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "out/system_ext_b"
sys.path[:0] = [str(ROOT / "src/system_ext/config"), str(HERE), str(ROOT / "tools"), str(ROOT / "src/system_ext/camera_replay")]
import guardian_mr_button as guardian
import replay_system_ext_base
import build_system_ext_replay_members
import build_system_ext_replay_motion
import build_camera_replay_files as earlier_camera
import verify_system_ext_members as sources
from replay_system_ext_base import Volume, base, TOOLS

LAYOUT = "2e88edcb39c8dd4d730e10ce7ff228be626e02918360cb87f3f653ec8f74cd2a"
TARGET = "ab1fcbb19d96de4d52d656e2183a2771a9d9e29e47c61896bf0d7c41d96241f4"
SIZE = 1357778944
BS = 4096
UPDATER = "/priv-app/OSUpdater/oat/arm64/OSUpdater.odex"
SHARED = {5497, 246496, 246497, 246498}
OLD = build_system_ext_replay_members.PINS | build_system_ext_replay_motion.TARGETS | earlier_camera.TARGETS
require = base.require


def plan() -> dict:
    raw = (HERE / "layout.lock.json").read_bytes()
    require(sha256(raw).hexdigest() == LAYOUT, "Layout recipe changed")
    data = json.loads(raw)
    require(data["schema"] == 1 and data["base"] == replay_system_ext_base.STAGES[-1].image_sha, "Unexpected baseline")
    history = data["history"]
    require([s["step"] for s in history] == [1, 2, 3, 4, *range(7, 149)], "Wrong parent sequence")
    require(history[-1]["image"] == TARGET, "Wrong last stage")
    require({k: v["sha256"] for k, v in data["members"].items() if k.startswith("V")} == OLD,
            "Missing superseded member recipes")
    return data


def collect(args, data: dict) -> dict[str, Path]:
    """Require disjoint source groups, including a verified V32 gateway build."""
    sources.validate_tag(args.run)
    tag = args.controller_run or args.run
    sources.validate_tag(tag)
    controller = ROOT / "out/system_ext" / ("controller-aligned-" + tag) / "vrx-controller-scaffold"
    receipt = json.loads(controller.with_name("registration.json").read_text("utf8"))
    code = ROOT / "src/system_ext"
    require(receipt == {"sha256": base.sha256(controller), "bytes": controller.stat().st_size,
                        "lock": base.sha256(code / "controller-source-lock.json"),
                        "recipe": base.sha256(code / "build_controller_scaffold.py"),
                        "local_deps": True, "historical": False}, "Invalid controller source receipt")
    key = "/bin/vrx-controller-scaffold"
    data["members"][key]["sha256"] = receipt["sha256"]
    earlier = sources.earlier(args.earlier)
    earlier[key[1:]] = controller
    files = {}
    for group in (sources.check_run(ROOT / "out/source_build" / args.run, sources.LANES),
                  earlier, sources.private_camera(args.camera),
                  sources.art_members(args.art), sources.gateway(args.pose_run)):
        for name, path in group.items():
            key = "/" + name
            require(key not in files, "Duplicate input " + key)
            require(path.resolve(strict=True) == path and path.stat().st_nlink == 1, "Unexpected source link")
            files[key] = path
    data["members"][CAMERA]["sha256"] = base.sha256(files[CAMERA])
    gateway = "/" + sources.POSE
    data["members"][gateway]["sha256"] = base.sha256(files[gateway])
    expected = {k: v["sha256"] for k, v in data["members"].items() if k.startswith("/") and "sha256" in v}
    expected.update(data["inplace"])
    require(files.keys() == expected.keys() and len(files) == 60, "Incomplete final source inventory")
    for key, path in files.items():
        require(base.sha256(path) == expected[key], "Unexpected source build: " + key)
    return files


def historical(sdk: Path, work: Path) -> dict[str, bytes]:
    """Only recompile old files whose allocations have observable effects in the final partition."""
    with tempfile.TemporaryDirectory(dir=work) as folder:
        result = build_system_ext_replay_members.members(sdk, Path(folder))
    for version in build_system_ext_replay_motion.TARGETS:
        result[version] = build_system_ext_replay_motion.build(version, sdk)
    print("Verified eight previous non-camera stages", flush=True)
    result.update(earlier_camera.build())
    require({k: sha256(v).hexdigest() for k, v in result.items()} == OLD, "Superseded member identity failure")
    return result


def detach(stream, volume) -> None:
    """Drop only the four shared references from the doomed V290 odex before debugfs rm."""
    node = volume.inode_at(UPDATER)
    require(volume.block_size == BS and volume.superblock.s_feature_ro_compat.value & 0x4000,
            "Unexpected shared block format")
    require(not volume.superblock.s_feature_ro_compat.value & 0x400, "Unsupported metadata checksums")
    words = (0x3f30a, 4, 0, 0, 10, 246494, 10, 1, 5497, 11, 6, 246504, 0, 0, 0)
    updated = (0x3f30a, 4, 0, 0, 2, 246494, 5, 5, 246499, 11, 6, 246504, 0, 0, 0)
    stream.seek(node.offset + 40)
    require(stream.read(60) == struct.pack("<15I", *words), "Updater extent identity")
    stream.seek(node.offset + 40)
    stream.write(struct.pack("<15I", *updated))
    stream.flush()
    require(not points(ranges(Volume(stream).inode_at(UPDATER))) & SHARED, "Updater still references shared data")


def ranges(node) -> list:
    require(node.has_extents, "Expected extent-based member")
    return [(e.ee_start, e.len) for e in node.extents]


def points(runs) -> set[int]:
    return {b for start, length in runs for b in range(start, start + length)}


def compact(blocks: set[int]):
    """Combine consecutive bitmap reservations in increasing order."""
    for _, rows in groupby(enumerate(sorted(blocks)), lambda item: item[1] - item[0]):
        items = [b for i, b in rows]
        yield items[0], len(items)


def write_inplace(stream, volume, path: str, content: bytes) -> None:
    """Equal-length in-place edits cannot alter the inode or a shared physical page."""
    n = volume.inode_at(path)
    require(n.i_size == len(content), "In-place file length differs: " + path)
    original = n.open().read()
    for e in n.extents:
        begin = e.ee_block * BS
        for j in range(e.len):
            pos = begin + j * BS
            old, new = original[pos:pos + BS], content[pos:pos + BS]
            if old == new:
                continue
            require(e.is_initialized and e.ee_start + j not in SHARED, "Invalid in-place data page")
            stream.seek((e.ee_start + j) * BS)
            require(stream.read(len(old)) == old, "Unexpected physical file contents")
            stream.seek((e.ee_start + j) * BS)
            stream.write(new)
    stream.flush()
    require(Volume(stream).inode_at(path).open().read() == content, "In-place verification failed")


def clock(epoch: int) -> str:
    return "set_current_time " + datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y%m%d%H%M%S")


# Reserve variable allocations until all fixed-size members are placed.
CAMERA = "/lib64/libvrx_meta_camera_backend.so"
KEYLAYOUT = "/usr/keylayout/gpio-keys.kl"
KEY_SOURCE = ROOT / "src/system_ext/config/gpio-keys.kl"


def install_keys(work: Path) -> list[str]:
    """Bind only the headset GPIO device. Do not change Generic.kl or headset jack keys."""
    raw = KEY_SOURCE.read_bytes()
    rows = [line.split() for line in raw.decode("ascii").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    require(rows == [["key", "115", "VOLUME_UP"], ["key", "114", "VOLUME_DOWN"],
                     ["key", "249", "TV_INPUT"]], "Unexpected headset key binding")
    (work / "gpio.kl").write_bytes(raw)
    (work / "gpio.label").write_bytes(b"u:object_r:system_file:s0\0")
    commands = ["cd /"]
    for path in ("/usr", "/usr/keylayout", KEYLAYOUT):
        file = path == KEYLAYOUT
        if file:
            # This debugfs treats write's destination as a literal entry name.
            commands.extend(["cd /usr/keylayout", "write gpio.kl gpio-keys.kl", "cd /"])
        else:
            commands.append("mkdir " + path)
        commands.extend([f"set_inode_field {path} uid 0", f"set_inode_field {path} gid 0",
                         f"set_inode_field {path} mode " + ("0100644" if file else "040755"),
                         f"ea_set -f gpio.label {path} security.selinux"])
    return commands

VARIABLE_MEMBERS = ("/bin/vrx-controller-scaffold", "/" + sources.POSE, CAMERA)


def schedule(work: Path, volume, info: dict, files: dict, previous: dict) -> list[str]:
    """Use the original allocator with reservations, preserving directory reuse and sparse files."""
    require(volume.superblock.s_free_blocks_count_lo == 986, "Unexpected V4 free space")
    free = set(range(325251, 326237))
    commands = []
    tracked = {}
    deferred = {}
    installed = set()
    empty = work / "empty"
    empty.write_bytes(b"")

    def mark(blocks, reserve):
        if reserve:
            require(not (free & blocks), "Duplicate block release")
            free.update(blocks)
        else:
            require(blocks <= free, f"Reservation conflict: {sorted(blocks - free)[:4]}")
            free.difference_update(blocks)
        for start, length in compact(blocks):
            commands.append(f"{'setb' if reserve else 'freeb'} {start} {length}")

    commands.append("setb 325251 986")
    for stage in info["history"]:
        for action in stage["operations"]:
            op, tail = action.split("/", 1)
            path = "/" + tail
            require(re.fullmatch(r"/[a-zA-Z0-9_+@./-]+", path) and ".." not in path, "Invalid member name")
            if op in ("-", "r"):
                blocks = tracked.pop(path, None)
                if blocks is None:
                    blocks = points(ranges(volume.inode_at(path)))
                require(not blocks & SHARED, "Unsafe removal of a shared extent")
                commands.append(("rm " if op == "-" else "rmdir ") + path)
                mark(blocks, True)
                continue
            require(path not in tracked, "Missing unlink before " + path)
            parent, name = path.rsplit("/", 1)
            parent = parent or "/"
            if op == "~":
                # This temporary entry is unlinked later and none of its data survives.
                commands.extend(["cd " + parent, "write empty " + name])
                tracked[path] = set()
                continue
            key = op if op in OLD else path
            require(op in {"+", "d"} or op in OLD, "Unknown operation")
            member = info["members"][key]
            require(key not in installed, "Duplicate installation " + key)
            installed.add(key)
            allocated = points(member["runs"])
            if path == "/lib64/libcvp2.so":
                mark({info["lib64_expand"]}, False)
            if key in VARIABLE_MEMBERS:
                require(allocated <= free, "Controller pages still live")
            else:
                mark(allocated, False)
            start = len(commands)
            commands.append(clock(member["mtime"]))
            token = f"file{len(installed)}"
            if op == "d":
                commands.append("mkdir " + path)
            else:
                if key in previous:
                    (work / token).write_bytes(previous[key])
                else:
                    shutil.copyfile(files[key], work / token)
                require(base.sha256(work / token) == member["sha256"], "Staged member changed")
                commands.extend(["cd " + parent, f"write {token} {name}"])
            label = f'u:object_r:{member["label"]}:s0\0'.encode("ascii")
            (work / (token + ".label")).write_bytes(label)
            commands.extend([
                f"set_inode_field {path} uid 0",
                f"set_inode_field {path} gid {member['gid']}",
                f"set_inode_field {path} mode 0{int(member['mode'], 8):o}",
                f"ea_set -f {token}.label {path} security.selinux",
            ])
            if key in VARIABLE_MEMBERS:
                deferred[key] = commands[start:]
                del commands[start:]
            tracked[path] = allocated
    require(installed == info["members"].keys(), "Incomplete installation")
    require(tracked.keys() == installed - OLD.keys(), "Temporary entry left behind")
    capacity = 1169 + sum(len(points(info["members"][p]["runs"])) for p in VARIABLE_MEMBERS)
    require(set(deferred) == set(VARIABLE_MEMBERS) and len(free) == capacity, f"Free count: {len(free)}")
    mark(free.copy(), False)
    for key in VARIABLE_MEMBERS:
        commands.extend(deferred[key])
    commands.append(clock(info["last_time"]))
    return commands


def assemble(work: Path, info: dict, files: dict, previous: dict) -> tuple[Path, dict]:
    image, stages = replay_system_ext_base.replay(work)
    with image.open("r+b") as stream:
        volume = Volume(stream)
        for path in info["inplace"]:
            write_inplace(stream, volume, path, files[path].read_bytes())
        detach(stream, volume)
        batch = schedule(work, Volume(stream), info, files, previous)
        batch.extend(install_keys(work))
        batch.extend(guardian.stage(work, Volume(stream)))
    script = work / "replay.txt"
    script.write_text("\n".join(batch) + "\n", encoding="ascii")
    log = work / "debugfs.log"
    code = base.run_tool([str(TOOLS / "debugfs.exe"), "-w", "-f", script.name, image.name], log, cwd=work)
    errors = [line for line in log.read_text("utf-8", errors="replace").splitlines()
              if line.strip() and not line.startswith(("debugfs ", "debugfs:", "Allocated inode:", "Setting current time"))]
    if errors:
        print("debugfs diagnostics", len(errors), errors[:5], flush=True)
    require(code == 0 and not errors, "debugfs failed")
    # The 146 batches now use one process. Restore the recorded cumulative
    # filesystem write counter after eliminating the superseded writes.
    with image.open("r+b") as stream:
        guardian.link_pages(stream, Volume(stream))
        volume = Volume(stream)
        sb = volume.superblock
        before = sb.s_kbytes_written
        require(sb.s_wtime == info["last_time"], "Unexpected close time")
        remaining = 1169 - 3 - 2 - guardian.PRIVATE_BLOCKS  # Key layout and two directories
        for path in VARIABLE_MEMBERS:
            sectors = volume.inode_at(path).i_blocks_lo
            require(sectors > 0 and sectors % (BS // 512) == 0, "Invalid allocation: " + path)
            remaining += len(points(info["members"][path]["runs"])) - sectors // (BS // 512)
        require(sb.s_free_blocks_count_lo == remaining and sb.s_free_inodes_count == 7,
                f"Wrong free counts: blocks {sb.s_free_blocks_count_lo}, inodes {sb.s_free_inodes_count}")
        stream.seek(1024 + 0x178)
        require(stream.read(8) == struct.pack("<Q", before), "Unexpected ext4 counter location")
        stream.seek(1024 + 0x178)
        stream.write(struct.pack("<Q", info["last_kbytes"]))
    check = work / "check.log"
    rc = base.run_tool([str(TOOLS / "e2fsck.exe"), "-fn", image.name], check, cwd=work)
    if rc:
        print(check.read_text("utf-8", errors="replace")[:950], flush=True)
    actual = base.sha256(image)
    return image, {
        "partition": "system_ext_b", "candidate_bytes": image.stat().st_size, "candidate_sha256": actual,
        "base_stages": stages, "e2fsck_exit": rc, "debugfs_exit": code, "layout": LAYOUT,
        "batch_write_counter": before, "original_write_counter": info["last_kbytes"],
        "source_file_count": len(files), "superseded_built": sorted(previous),
        "prebuilt": {}, "pose_sha256": info["members"]["/" + sources.POSE]["sha256"], "device_access": False, "deployable": False,
        "readback_used_as_build_input": False, "historical_binary_used_as_build_input": False,
    }


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--controller-run", help="Separate incremental controller build tag")
    parser.add_argument("--earlier", required=True)
    parser.add_argument("--camera", required=True)
    parser.add_argument("--art", required=True, type=Path)
    parser.add_argument("--pose-run", required=True, help="Source-built V32 gateway run tag")
    parser.add_argument("--sdk-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args()


def main() -> int:
    args = arguments()
    dest = args.output.resolve()
    require(dest.parent == OUT and not dest.exists(), "Specify a fresh child of out/system_ext_b")
    info = plan()
    files = collect(args, info)
    print("Verified final member set", len(files), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT) as folder:
        work = Path(folder) / "work"
        earlier_camera.pair.create_private(work)
        previous = historical(args.sdk_root.resolve(), work)
        print("Verified all ten previous versions", flush=True)
        image, report = assemble(work, info, files, previous)
        require(report["e2fsck_exit"] == 0, "Filesystem check failed")
        require(image.stat().st_size == SIZE, "SYSTEM_EXT partition length changed")
        key = "/bin/vrx-controller-scaffold"
        with image.open("rb") as stream:
            fs = Volume(stream)
            report["guardian_mr_button"] = guardian.verify(fs)
            require(fs.inode_at(KEYLAYOUT).open().read() == KEY_SOURCE.read_bytes(), "Incorrect GPIO mapping")
            for name, source in files.items():
                require(sha256(fs.inode_at(name).open().read()).hexdigest() == base.sha256(source),
                        "Assembled file differs from source: " + name)
        report.update(controller_run=args.controller_run or args.run,
                      controller_sha256=info["members"][key]["sha256"],
                      keylayout_sha256=base.sha256(KEY_SOURCE),
                      camera_sha256=info["members"][CAMERA]["sha256"],
                      matches_historical_image=report["candidate_sha256"] == TARGET, runtime_validated=False)
        report.update(run=args.run, earlier=args.earlier, camera=args.camera, art=args.art.name, pose_run=args.pose_run)
        earlier_camera.pair.create_private(dest)
        image.rename(dest / "system_ext_b.img")
        (dest / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
