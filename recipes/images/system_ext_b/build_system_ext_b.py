"""Assemble current SYSTEM_EXT members from verified source builds."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import sys
import tempfile
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "out/system_ext_b"
sys.path[:0] = [str(ROOT / "src/system_ext/config"), str(HERE), str(ROOT / "tools")]
import controller_models
import controller_prompts
import display_rotation
import vrx_controller_geometry as geometry
TOOLS = ROOT / "toolchain/local/ext4"
READER = ROOT / "toolchain/local/python-ext4"
QUEST = ROOT / "inputs/quest_pro_v74/partitions/quest_system_ext.img"
QUEST_SHA = "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b"
sys.path[:0] = [str(HERE.parent / "system_base"), str(READER)]
import build_system_base as base
from ext4 import Volume
import verify_system_ext_members as sources
import build_camera_factory_pair as camera_pair

LAYOUT = "b6aecae8b7189b133a368b74db538d73d5959184ddedd04357cd054b9de6befa"
SIZE = 1357778944
BS = 4096
UPDATER = "/priv-app/OSUpdater/oat/arm64/OSUpdater.odex"
SHARED = {5497, 246496, 246497, 246498}
require = base.require


def plan() -> dict:
    raw = (HERE / "layout.lock.json").read_bytes()
    require(sha256(raw).hexdigest() == LAYOUT, "Layout recipe changed")
    data = json.loads(raw)
    require(data["schema"] == 2 and data["base"] == QUEST_SHA,
            "Unexpected baseline")
    for key in ("members", "remove", "rmdir", "inplace"):
        require(len(data[key]) == len(set(data[key])), "Duplicate path")
        for path in data[key]:
            require(re.fullmatch(r"/[a-zA-Z0-9_+@./-]+", path) and ".." not in path, "Invalid member")
    return data


IMU = "/lib64/libvrx_meta_imu.so"
SERVICE = "/bin/vrx-meta-imu-service"


def verified_imu(tag):
    paths = sources.earlier(tag)
    lib, service = paths[IMU[1:]], paths[SERVICE[1:]]
    code = ROOT / "src/system_recovery"
    lock = base.sha256(code / "imu_library/source-lock.json")
    a = json.loads(lib.with_name("result.json").read_text("utf8"))
    b = json.loads(service.with_name("service-result.json").read_text("utf8"))
    for path, row, size in ((lib, a, "bytes"), (service, b, "size")):
        require(row["status"] == "source_build_passed" and row["device_access"] is False and
                row["source_lock_sha256"] == lock and row[size] == path.stat().st_size and
                row["sha256"] == base.sha256(path) and row["deployable"] is False, "Invalid IMU receipt")
    require(a["recipe_sha256"] == base.sha256(code / "imu_library/build_imu_library.py") and
            a["historical_binary_used_as_build_input"] is False and a["readback_used_as_build_input"] is False and
            b["source_sha256"] == base.sha256(code / "imu_service/vrx_meta_imu_service.cpp") and
            b["historic_binary_used"] is False and b["stock_only_dependencies"] is True and
            b["fresh_dependency_sha256"] == a["sha256"] == base.sha256(service.with_name(lib.name)),
            "Different IMU source or link dependency")
    return {IMU: lib, SERVICE: service}


def collect(args, data: dict) -> dict[str, Path]:
    """Require disjoint source groups, including a verified gateway build."""
    sources.validate_tag(args.run)
    tag = args.controller_run or args.run
    sources.validate_tag(tag)
    controller = ROOT / "out/system_ext" / ("controller-aligned-" + tag) / "vrx-controller-scaffold"
    receipt = json.loads(controller.with_name("registration.json").read_text("utf8"))
    code = ROOT / "src/system_ext"
    require(receipt == {"sha256": base.sha256(controller), "bytes": controller.stat().st_size,
                        "lock": base.sha256(code / "controller-source-lock.json"),
                        "recipe": base.sha256(code / "build_controller_scaffold.py"),
                        "geometry": base.sha256(Path(geometry.__file__)), "sctrl": geometry.SCTRL_PIN,
                        "local_deps": True, "historical": False}, "Invalid controller source receipt")
    geometry.verify_installed_profiles(controller.read_bytes())
    key = "/bin/vrx-controller-scaffold"
    data["members"][key]["sha256"] = receipt["sha256"]
    earlier = sources.earlier(args.earlier)
    earlier[key[1:]] = controller
    for name, artifact in verified_imu(args.imu_run or args.earlier).items():
        earlier[name[1:]] = artifact
        data["members"][name]["sha256"] = base.sha256(artifact)
    config_tag = args.config_run or args.run
    sources.validate_tag(config_tag)
    lanes = sources.LANES.copy()
    config = {"system-ext-config": lanes.pop("system-ext-config")}
    files = {}
    for group in (sources.check_run(ROOT / "out/source_build" / args.run, lanes),
                  sources.check_run(ROOT / "out/source_build" / config_tag, config),
                  earlier, sources.private_camera(args.camera),
                  sources.art_members(args.art), sources.gateway(args.pose_run)):
        for name, path in group.items():
            key = "/" + name
            require(key not in files, "Duplicate input " + key)
            require(path.resolve(strict=True) == path and path.stat().st_nlink == 1, "Unexpected source link")
            files[key] = path
    for name in sources.SERVICE_OUTPUTS:
        path = "/" + name
        if path in data["inplace"]:
            data["inplace"][path] = base.sha256(files[path])
        else:
            require(data["members"][path].get("source_receipt"), "Missing source binding: " + path)
            data["members"][path]["sha256"] = base.sha256(files[path])
    for component in (CAMERA, CAMERA_SERVICE):
        data["members"][component]["sha256"] = base.sha256(files[component])
    gateway = "/" + sources.POSE
    data["members"][gateway]["sha256"] = base.sha256(files[gateway])
    expected = {k: v["sha256"] for k, v in data["members"].items() if k.startswith("/") and "sha256" in v}
    expected.update(data["inplace"])
    require(files.keys() == expected.keys() and len(files) == 60, "Incomplete final source inventory")
    for key, path in files.items():
        require(base.sha256(path) == expected[key], "Unexpected source build: " + key)
    return files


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


CAMERA = "/lib64/libvrx_meta_camera_backend.so"
CAMERA_SERVICE = "/bin/vrx-meta-camera-service"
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

def schedule(work: Path, volume, info: dict, files: dict) -> list[str]:
    """Unlink stock replacements once, then install the final tree parent first."""
    commands = [clock(info["last_time"])]
    for path in info["remove"]:
        require(not points(ranges(volume.inode_at(path))) & SHARED, "Unsafe unlink: " + path)
        commands.append("rm " + path)
    commands.extend("rmdir " + path for path in info["rmdir"])
    for index, (path, member) in enumerate(info["members"].items()):
        token = f"file{index}"
        commands.append(clock(member["mtime"]))
        if int(member["mode"], 8) & 0o170000 == 0o040000:
            commands.extend(["cd /", "mkdir " + path])
        else:
            shutil.copyfile(files[path], work / token)
            require(base.sha256(work / token) == member["sha256"], "Staged member changed")
            parent, name = path.rsplit("/", 1)
            commands.extend(["cd " + (parent or "/"), f"write {token} {name}"])
        (work / (token + ".label")).write_bytes(f'u:object_r:{member["label"]}:s0\0'.encode("ascii"))
        commands.extend([
            f"set_inode_field {path} uid 0",
            f"set_inode_field {path} gid {member['gid']}",
            f"set_inode_field {path} mode 0{int(member['mode'], 8):o}",
            f"ea_set -f {token}.label {path} security.selinux",
        ])
    commands.append(clock(info["last_time"]))
    return commands


def verify_stock_guardian(volume):
    """Guardian must load its embedded Quest Pro library and original resources."""
    app = "/priv-app/Guardian"
    with QUEST.open("rb") as stream:
        donor = Volume(stream)
        def names(fs):
            return sorted(entry.name_bytes for entry, _ in fs.inode_at(app).opendir())

        require(names(donor) == names(volume), "Unexpected Guardian library override")
        path = app + "/Guardian.apk"
        require(volume.inode_at(path).open().read() == donor.inode_at(path).open().read(),
                "Guardian APK differs from Quest Pro")


def assemble(work: Path, info: dict, files: dict) -> tuple[Path, dict]:
    for name, pin in base.TOOLS.items():
        require(base.sha256(TOOLS / name) == pin, "Unverified tool " + name)
    require(base.ext4_fingerprint(READER) == base.EXT4_PY_SHA, "Wrong ext4 reader")
    image = work / "system_ext.img"
    with QUEST.open("rb") as source, image.open("xb") as dest:
        shutil.copyfileobj(source, dest, 4 << 20)
    require(base.sha256(image) == QUEST_SHA, "Unexpected stock SYSTEM_EXT")
    with image.open("r+b") as stream:
        volume = Volume(stream)
        for path in info["inplace"]:
            write_inplace(stream, volume, path, files[path].read_bytes())
        detach(stream, volume)
        batch = schedule(work, Volume(stream), info, files)
        batch.extend(install_keys(work))
        batch.extend(controller_models.stage(work))
        batch.extend(controller_prompts.stage(work))
        batch.extend(display_rotation.stage(work))
    script = work / "install.txt"
    script.write_text("\n".join(batch) + "\n", encoding="ascii")
    log = work / "debugfs.log"
    code = base.run_tool([str(TOOLS / "debugfs.exe"), "-w", "-f", script.name, image.name], log, cwd=work)
    errors = [line for line in log.read_text("utf-8", errors="replace").splitlines()
              if line.strip() and not line.startswith(("debugfs ", "debugfs:", "Allocated inode:", "Setting current time"))]
    if errors:
        print("debugfs diagnostics", len(errors), errors[:16], flush=True)
    require(code == 0 and not errors, "debugfs failed")
    with image.open("rb") as stream:
        volume = Volume(stream)
        sb = volume.superblock
        free_blocks = sb.s_free_blocks_count_lo
        free_inodes = sb.s_free_inodes_count
        require(free_blocks > 0 and free_inodes > 0, "No SYSTEM_EXT space left")
    check = work / "check.log"
    rc = base.run_tool([str(TOOLS / "e2fsck.exe"), "-fn", image.name], check, cwd=work)
    if rc:
        print(check.read_text("utf-8", errors="replace")[:950], flush=True)
    actual = base.sha256(image)
    return image, {
        "partition": "system_ext_b", "candidate_bytes": image.stat().st_size, "candidate_sha256": actual,
        "input_sha256": QUEST_SHA, "e2fsck_exit": rc, "debugfs_exit": code, "layout": LAYOUT,
        "free_blocks": free_blocks, "free_inodes": free_inodes,
        "source_file_count": len(files), "assembly": "final-members",
        "prebuilt": {}, "pose_sha256": info["members"]["/" + sources.POSE]["sha256"], "device_access": False, "deployable": False,
        "readback_used_as_build_input": False, "historical_binary_used_as_build_input": False,
    }


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--controller-run", help="Separate incremental controller build tag")
    parser.add_argument("--imu-run")
    parser.add_argument("--config-run")
    parser.add_argument("--earlier", required=True)
    parser.add_argument("--camera", required=True)
    parser.add_argument("--art", required=True, type=Path)
    parser.add_argument("--pose-run", required=True, help="Source-built gateway run tag")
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
        camera_pair.create_private(work)
        image, report = assemble(work, info, files)
        require(report["e2fsck_exit"] == 0, "Filesystem check failed")
        require(image.stat().st_size == SIZE, "SYSTEM_EXT partition length changed")
        key = "/bin/vrx-controller-scaffold"
        with image.open("rb") as stream:
            fs = Volume(stream)
            verify_stock_guardian(fs)
            report["controller_models"] = controller_models.verify(fs, work)
            report["controller_prompts"] = controller_prompts.verify(fs, work)
            report["display_rotation"] = display_rotation.verify(fs, work)
            require(fs.inode_at(KEYLAYOUT).open().read() == KEY_SOURCE.read_bytes(), "Incorrect GPIO mapping")
            for name, source in files.items():
                require(sha256(fs.inode_at(name).open().read()).hexdigest() == base.sha256(source),
                        "Assembled file differs from source: " + name)
        report.update(imu_run=args.imu_run or args.earlier, config_run=args.config_run or args.run,
                      controller_run=args.controller_run or args.run,
                      controller_sha256=info["members"][key]["sha256"],
                      keylayout_sha256=base.sha256(KEY_SOURCE),
                      camera_sha256=info["members"][CAMERA]["sha256"],
                      runtime_validated=False)
        report.update(run=args.run, earlier=args.earlier, camera=args.camera, art=args.art.name, pose_run=args.pose_run)
        camera_pair.create_private(dest)
        image.rename(dest / "system_ext_b.img")
        (dest / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
