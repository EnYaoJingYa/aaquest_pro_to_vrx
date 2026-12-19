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
sys.path[:0] = [str(HERE), str(ROOT / "tools"), str(ROOT / "src/system_ext/camera_replay")]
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
    files = {}
    for group in (sources.check_run(ROOT / "out/source_build" / args.run, sources.LANES),
                  sources.earlier(args.earlier), sources.private_camera(args.camera),
                  sources.art_members(args.art), sources.gateway(args.pose_run)):
        for name, path in group.items():
            key = "/" + name
            require(key not in files, "Duplicate input " + key)
            require(path.resolve(strict=True) == path and path.stat().st_nlink == 1, "Unexpected source link")
            files[key] = path
    expected = {k: v["sha256"] for k, v in data["members"].items() if k.startswith("/") and "sha256" in v}
    expected.update(data["inplace"])
    require(files.keys() == expected.keys() and len(files) == 60, "Incomplete final source inventory")
    require(expected["/" + sources.POSE] == sources.POSE_PIN, "Unexpected gateway identity")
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


def schedule(work: Path, volume, info: dict, files: dict, previous: dict) -> list[str]:
    """Use the original allocator with reservations, preserving directory reuse and sparse files."""
    require(volume.superblock.s_free_blocks_count_lo == 986, "Unexpected V4 free space")
    free = set(range(325251, 326237))
    commands = []
    tracked = {}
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
            mark(allocated, False)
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
            tracked[path] = allocated
    require(installed == info["members"].keys(), "Incomplete installation")
    require(tracked.keys() == installed - OLD.keys(), "Temporary entry left behind")
    require(len(free) == 1169, f"Free count: {len(free)}")
    mark(free.copy(), False)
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
    script = work / "replay.txt"
    script.write_text("\n".join(batch) + "\n", encoding="ascii")
    log = work / "debugfs.log"
    code = base.run_tool([str(TOOLS / "debugfs.exe"), "-w", "-f", script.name, image.name], log, cwd=work)
    errors = [line for line in log.read_text("utf-8", errors="replace").splitlines()
              if line.strip() and not line.startswith(("debugfs ", "debugfs:", "Allocated inode:", "Setting current time"))]
    if errors:
        print("debugfs diagnostics", len(errors), errors[:5], flush=True)
    require(code == 0, "debugfs failed")
    # The 146 batches now use one process. Restore the recorded cumulative
    # filesystem write counter after eliminating the superseded writes.
    with image.open("r+b") as stream:
        volume = Volume(stream)
        sb = volume.superblock
        before = sb.s_kbytes_written
        require(sb.s_wtime == info["last_time"], "Unexpected close time")
        require(sb.s_free_blocks_count_lo == 1169 and sb.s_free_inodes_count == 13,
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
        "prebuilt": {}, "pose_sha256": sources.POSE_PIN, "device_access": False, "deployable": False,
        "readback_used_as_build_input": False, "historical_binary_used_as_build_input": False,
    }


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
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
        require(image.stat().st_size == SIZE and report["candidate_sha256"] == TARGET,
                "Image mismatch: " + report["candidate_sha256"])
        report.update(run=args.run, earlier=args.earlier, camera=args.camera, art=args.art.name, pose_run=args.pose_run)
        earlier_camera.pair.create_private(dest)
        image.rename(dest / "system_ext_b.img")
        (dest / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
