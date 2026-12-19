"""Build only reviewed benign PRODUCT deltas on a pinned original image.

This is an offline candidate recipe, not a deployable or exact-V365 claim.
The reference image is only read for comparison, never used as build input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

SOURCE_SHA = "4752ae78d0cf103ad5a2849b26209879cefec362f22d663878832af079fc28da"
REFERENCE_SHA = "6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d"
EXT4_PY_SHA = "a416e4d414aaef75214b3c977692275ec0b9351b0a59edcdd90237cfbc52275a"
CRC_EXTENSION_SHA = "15bcc02b5bbab49ec983cef4ccc7d9f42ef1f111935943a8e2b392ed1f8a7e13"
PROP_SHA = "a156667275e75d309890133a19692b8af1c6687988ef7d724c8b3fffef59cdf3"
V2_PROP_SHA = "2f51f56d73b1c59318ceb75c117c62ab763cb6e734c9bc8390a56c37f7de23c5"
TARGET_PROP_SHA = "4a801b8a322a0c2c76470c394e00a7c303b003a27693f6ee98adca2f76c2f276"
V2_IMAGE_SHA = "d496483c7dc33a2dfa10d49d21bb485176735fe1df31c98fe7b7527f9f05eb76"
TIMEWARP_IMAGE_SHA = "34d454887be1f89ec79d29c7afe899f0bfbf02904804962ab13a214ea75eff69"
STAGE1_TIME = "20261116141020"  # probe_usb_v2 build: 2026-11-16 14:10:20 UTC
STAGE2_TIME = "20261214170013"  # offline_vrx_product_features build: 2026-12-14 17:00:13 UTC
SYSTEM_FILE_LABEL = b"u:object_r:system_file:s0\0"
IMAGE_BYTES = 339931136
REMOVALS = {
    "/etc/permissions/oculus.hardware.vr.eyetracking.xml": "e0e177f5b75f377d11735ca79036e2bd43687f825e7570e31350021f8b0c7dff",
    "/etc/permissions/oculus.hardware.vr.facetracking.xml": "ac8963b0feb13f60d762937d128c93ad567dc230b02d3d634c7ea3375e1142fb",
}
TOOLS = {
    "debugfs.exe": "cb2228400b88b60e685d7ca8815b7f3d7773aeb53f2943586545b66568dd745a",
    "e2fsck.exe": "aadfcfbb1f69e2e4af9980c566f718d34177acb4529a6ae29af4f2f01984f378",
    "cygblkid-1.dll": "876bff927ac5f50be592153599f2a24b3eac7d857ae208294580325aadcdf6a1",
    "cygcom_err-2.dll": "00ae02a58608150cd8769e63516107e48536405b39034c906740bdc2594fced5",
    "cyge2p-2.dll": "78ac95572cfc877698bb0b5387b01923bf6e5681b3c6bd8335bec1e54a595389",
    "cygext2fs-2.dll": "b958e08a0c03bb5c48905f2360e97bac82379ea038efc946490bc9d91bb34778",
    "cyggcc_s-seh-1.dll": "457fe25a2e7c489654d8f4b5ab384485a3f4acc86d9d00c3835dbae9072317a8",
    "cygiconv-2.dll": "ef60ac449ec718c1724bad21c9e0c9904659ada9644f3ac7ea8ad5d5b8d8140e",
    "cygintl-8.dll": "898d8279da22f88fad04ee2ed9a82572a6bc6b425893849bcb8ecac76148fe48",
    "cygss-2.dll": "ebffb56beb6059cb3970c288e157ada1168079e6825bf438c16a451f67051720",
    "cyguuid-1.dll": "9abd4a72f3144c9aa9d7b61bf4d57794859434067d93ac998eecf911bcfe6b47",
    "cygwin1.dll": "ed9d5379061e5de79c3375cc62246c2142ea1c97d94f4d16bfbea6fb1b7fc889",
}


def sha256(path: Path, offset: int = 0) -> str:
    """Hash a file or a trailing range without modifying it."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        stream.seek(offset)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def save_json(path: Path, value: Any) -> None:
    """Write one generated report, only to the verified output directory."""
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def require(condition: bool, message: str) -> None:
    """Fail closed on unmet preconditions, rather than publish false success."""
    if not condition:
        raise RuntimeError(message)


def int_value(value: Any) -> int:
    """Normalize ctypes-backed enum fields used by the ext4 reader."""
    return int(getattr(value, "value", value))


def ext4_fingerprint(directory: Path) -> str:
    """Pin the exact local Python reader and bundled Python dependencies."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*.py")):
        if "__pycache__" not in path.parts:
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verify_pins(source: Path, reference: Path | None, toolchain: Path, ext4_module: Path) -> None:
    """Validate exact input/tool versions before any image copy or mutation."""
    pinned_inputs = [(source, SOURCE_SHA)]
    if reference is not None:
        pinned_inputs.append((reference, REFERENCE_SHA))
    for path, expected in pinned_inputs:
        require(path.is_file(), f"Missing input: {path}")
        require(path.stat().st_size == IMAGE_BYTES, f"Unexpected image length: {path}")
        require(sha256(path) == expected, f"Input SHA256 mismatch: {path}")
    for name, expected in TOOLS.items():
        require(sha256(toolchain / name) == expected, f"Tool SHA256 mismatch: {name}")
    require(ext4_fingerprint(ext4_module) == EXT4_PY_SHA, "Python ext4 reader fingerprint mismatch")
    require(sha256(ext4_module / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_EXTENSION_SHA, "CRC extension fingerprint mismatch")


def verified_output(directory: Path) -> Path:
    """Allow fresh build directories only below this project's out/product."""
    project = Path(__file__).resolve().parents[3]
    allowed = project / "out" / "product"
    candidate = directory.absolute()
    require(candidate != allowed and allowed in candidate.parents, "Output must be a fresh child of out/product")
    for item in [candidate, *candidate.parents]:
        if item == project.parent:
            break
        if item.exists():
            require(not item.is_symlink(), f"Symlink output component is forbidden: {item}")
            attributes = getattr(item.stat(), "st_file_attributes", 0)
            require(not (attributes & 0x400), f"Reparse-point output component is forbidden: {item}")
    require(not candidate.exists(), f"Refusing to overwrite an existing output: {candidate}")
    require(allowed.resolve() in candidate.resolve().parents, "Resolved output escaped out/product")
    return candidate


def snapshot(image: Path) -> dict[str, Any]:
    """Read every reachable path, file content and filesystem permission metadata.

    No path is silently skipped. Times/extents are excluded from the
    semantic comparison because filesystem bookkeeping is not content parity.
    """
    from ext4 import Volume
    records: dict[str, Any] = {}
    seen_directories: set[int] = set()
    with image.open("rb") as stream:
        volume = Volume(stream, offset=0)
        pending = [("/", volume.root)]
        while pending:
            path, inode = pending.pop()
            mode = int_value(inode.i_mode)
            kind = mode >> 12
            linux = inode.osd2.linux2
            row: dict[str, Any] = {
                "type": kind,
                "mode": mode,
                "uid": int(inode.i_uid) | (int(linux.l_i_uid_high) << 16),
                "gid": int(inode.i_gid) | (int(linux.l_i_gid_high) << 16),
                "links": int(inode.i_links_count),
                "xattrs": {key: bytes(value).hex() for key, value in inode.xattrs},
            }
            if kind == 4:
                require(inode.i_no not in seen_directories, f"Directory cycle: {path}")
                seen_directories.add(inode.i_no)
                for entry, _ in inode.opendir():
                    name = entry.name_bytes
                    if name in (b".", b"..") or int(entry.inode) == 0:
                        continue
                    child = path.rstrip("/") + "/" + name.decode("utf-8", errors="strict")
                    pending.append((child, volume.inodes[int(entry.inode)]))
            elif kind in (8, 10):
                if kind == 10:
                    data = inode.readlink()
                    row["size"] = len(data)
                    row["sha256"] = hashlib.sha256(data).hexdigest()
                    row["symlink_target_hex"] = data.hex()
                else:
                    digest = hashlib.sha256()
                    with inode.open() as content:
                        for chunk in iter(lambda: content.read(1024 * 1024), b""):
                            digest.update(chunk)
                    row["size"] = int(inode.i_size)
                    row["sha256"] = digest.hexdigest()
            else:
                raise RuntimeError(f"Unsupported filesystem entry type {kind}: {path}")
            records[path] = row
        sb = volume.superblock
        block_size = 1024 << int(sb.s_log_block_size)
        blocks = int(sb.s_blocks_count_lo) | (int(sb.s_blocks_count_hi) << 32)
        filesystem_bytes = block_size * blocks
    return {
        "image_sha256": sha256(image),
        "image_bytes": image.stat().st_size,
        "ext4_bytes": filesystem_bytes,
        "tail_sha256": sha256(image, filesystem_bytes),
        "entry_count": len(records),
        "file_count": sum(row["type"] == 8 for row in records.values()),
        "directory_count": sum(row["type"] == 4 for row in records.values()),
        "entries": records,
    }


def tree_diff(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """Compare names/content plus ownership, mode, links and all xattrs."""
    before, after = left["entries"], right["entries"]
    return {
        "removed": sorted(before.keys() - after.keys()),
        "added": sorted(after.keys() - before.keys()),
        "changed": {
            path: sorted(key for key in before[path].keys() | after[path].keys() if before[path].get(key) != after[path].get(key))
            for path in sorted(before.keys() & after.keys()) if before[path] != after[path]
        },
    }


def stage_usb_adb(candidate: Path, output: Path, toolchain: Path) -> dict[str, Any]:
    """Recreate the reviewed probe_usb_v2 USB-ADB build.prop replacement."""
    from ext4 import Volume

    with candidate.open("rb") as stream:
        volume = Volume(stream, offset=0)
        data = volume.inode_at("/etc/build.prop").open().read()
    require(hashlib.sha256(data).hexdigest() == PROP_SHA, "Unexpected source build.prop")
    old = b"\npersist.sys.usb.config=none\n"
    new = b"\npersist.sys.usb.config=adb\n"
    require(data.count(old) == 1, "Expected one original USB configuration")
    updated = data.replace(old, new)
    require(
        hashlib.sha256(updated).hexdigest() == V2_PROP_SHA,
        "USB-ADB build.prop does not match the historical V2 content identity",
    )
    prop = output / "product_build.prop"
    prop.write_bytes(updated)
    label = output / "product_build.prop.security.selinux"
    label.write_bytes(SYSTEM_FILE_LABEL)
    commands = output / "stage1-usb-adb.debugfs.txt"
    commands.write_text(
        f"set_current_time {STAGE1_TIME}\n"
        "rm /etc/build.prop\n"
        "cd /etc\n"
        "write product_build.prop build.prop\n"
        "set_inode_field /etc/build.prop uid 0\n"
        "set_inode_field /etc/build.prop gid 0\n"
        "set_inode_field /etc/build.prop mode 0100644\n"
        "ea_set -f product_build.prop.security.selinux /etc/build.prop security.selinux\n",
        encoding="ascii",
    )
    rc = run_tool(
        [str(toolchain / "debugfs.exe"), "-w", "-f", str(commands), str(candidate)],
        output / "debugfs-usb-adb.log",
        cwd=output,
    )
    require(rc == 0, f"debugfs USB-ADB stage failed: {rc}")
    require(sha256(candidate) == V2_IMAGE_SHA, "V2 USB-ADB stage image identity differs")
    return {
        "path": "/etc/build.prop",
        "property": "persist.sys.usb.config",
        "before": "none",
        "after": "adb",
        "stage_image_sha256": V2_IMAGE_SHA,
    }


def patch_geometry(candidate: Path) -> dict[str, Any]:
    """Replace one reviewed, same-length display property only.

    Resolve bytes through this file's ext4 extents instead of searching the image
    globally. This preserves file metadata. USB/debug properties are not changed.
    """
    from ext4 import Volume
    old = b"ro.ovr.timewarpViewportWidth=3600\n"
    new = b"ro.ovr.timewarpViewportWidth=4560\n"
    with candidate.open("rb") as stream:
        volume = Volume(stream, offset=0)
        inode = volume.inode_at("/etc/build.prop")
        data = inode.open().read()
        require(hashlib.sha256(data).hexdigest() == V2_PROP_SHA, "Unexpected V2 build.prop")
        require(data.count(old) == 1, "Expected one original viewport property")
        require(b"persist.sys.usb.config=adb\n" in data, "Expected reviewed USB ADB configuration")
        require(not inode.is_inline and inode.has_extents, "Unsupported build.prop storage")
        file_offset = data.index(old)
        block_size = inode.block_size
        extents = [(int(e.ee_block), e.len, e.ee_start, e.is_initialized) for e in inode.extents]
    with candidate.open("r+b") as stream:
        for index, (before, after) in enumerate(zip(old, new)):
            if before == after:
                continue
            logical, within = divmod(file_offset + index, block_size)
            matches = [e for e in extents if e[3] and e[0] <= logical < e[0] + e[1]]
            require(len(matches) == 1, "Ambiguous initialized extent")
            start, _, physical, _ = matches[0]
            offset = (physical + logical - start) * block_size + within
            stream.seek(offset)
            require(stream.read(1) == bytes([before]), "Raw-byte precondition mismatch")
            stream.seek(offset)
            stream.write(bytes([after]))
    with candidate.open("rb") as stream:
        volume = Volume(stream, offset=0)
        patched = volume.inode_at("/etc/build.prop").open().read()
    require(
        hashlib.sha256(patched).hexdigest() == TARGET_PROP_SHA,
        "Viewport-patched build.prop differs from the reviewed B-base identity",
    )
    require(sha256(candidate) == TIMEWARP_IMAGE_SHA, "Timewarp stage image identity differs")
    return {
        "property": "ro.ovr.timewarpViewportWidth",
        "before": "3600",
        "after": "4560",
        "stage_image_sha256": TIMEWARP_IMAGE_SHA,
    }


def run_tool(arguments: list[str], logfile: Path, cwd: Path | None = None) -> int:
    """Run a pinned local filesystem tool without shell/network/device access."""
    result = subprocess.run(
        arguments,
        cwd=cwd,
        capture_output=True,
        timeout=120,
        check=False,
        env={**os.environ, "TZ": "UTC"},
    )
    logfile.write_bytes(result.stdout + result.stderr)
    return result.returncode


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse required build inputs and an optional independent comparison reference."""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "toolchain", "ext4-module", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--reference", type=Path, help="Optional V365 comparison only; generation does not require it")
    parser.add_argument("--features-only", action="store_true", help="Do not apply the reviewed viewport geometry change")
    return parser.parse_args(argv)


def main() -> int:
    """Run validation, copy, bounded edits, optional comparison, and integrity checks."""
    args = parse_arguments()
    source = args.source.resolve()
    reference = args.reference.resolve() if args.reference is not None else None
    toolchain, ext4_module = args.toolchain.resolve(), args.ext4_module.resolve()
    output = verified_output(args.output)
    verify_pins(source, reference, toolchain, ext4_module)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ext4_module))
    output.mkdir(parents=True)
    candidate = output / "product.candidate.img"
    report: dict[str, Any] = {
        "status": "running", "deployable": False,
        "scope": "Offline nonsecurity feature declarations and optional display geometry only",
        "input_sha256": SOURCE_SHA, "reference_sha256": REFERENCE_SHA if reference is not None else None,
        "inputs": {"source": str(source), "reference": str(reference) if reference is not None else None},
        "reference_compared": reference is not None,
        "tool_sha256": TOOLS,
        "exact_v365_match_claimed": False,
        "filesystem_check_is_not_verified_boot_validation": True,
        "security_configuration_changed": False,
        "debugfs_bookkeeping_times_utc": {
            "usb_adb_parent": "2026-11-16T14:10:20Z",
            "feature_cleanup": "2026-12-14T17:00:13Z",
        },
        "comparison_fields": ["path", "type", "content_sha256", "size", "uid", "gid", "mode", "links", "xattrs"],
        "comparison_exclusions": ["timestamps", "inode_number", "extent_placement", "free_space", "superblock_bookkeeping"],
    }
    exit_code = 1
    try:
        baseline = snapshot(source)
        target = snapshot(reference) if reference is not None else None
        save_json(output / "source-tree.json", baseline)
        if target is not None:
            save_json(output / "reference-tree.json", target)
        for path, expected in REMOVALS.items():
            require(baseline["entries"][path]["sha256"] == expected, f"Feature declaration mismatch: {path}")
        rc = run_tool([str(toolchain / "e2fsck.exe"), "-fn", str(source)], output / "fsck-source.txt")
        require(rc == 0, f"Original filesystem not clean: e2fsck exit {rc}")
        shutil.copyfile(source, candidate)
        require(sha256(candidate) == SOURCE_SHA, "Fresh copy hash mismatch")
        if not args.features_only:
            report["usb_adb_change"] = stage_usb_adb(candidate, output, toolchain)
            report["geometry_change"] = patch_geometry(candidate)
        commands = output / "remove-two.debugfs.txt"
        commands.write_text(
            f"set_current_time {STAGE2_TIME}\n"
            + "".join(f"rm {path}\n" for path in REMOVALS),
            encoding="ascii",
        )
        rc = run_tool(
            [str(toolchain / "debugfs.exe"), "-w", "-f", str(commands), str(candidate)],
            output / "debugfs.log",
        )
        require(rc == 0, f"debugfs failed: {rc}")
        if not args.features_only:
            require(sha256(candidate) == REFERENCE_SHA,
                    "Final PRODUCT does not match the reviewed 2026-12-18 B-base identity")
        rc = run_tool([str(toolchain / "e2fsck.exe"), "-fn", str(candidate)], output / "fsck-candidate.txt")
        report["e2fsck_exit"] = rc
        require(rc == 0, f"Candidate filesystem not clean: e2fsck exit {rc}")
        generated = snapshot(candidate)
        save_json(output / "candidate-tree.json", generated)
        changes = tree_diff(baseline, generated)
        expected_changed = (
            {}
            if args.features_only
            else {"/etc/build.prop": ["sha256", "size"]}
        )
        require(changes == {"removed": sorted(REMOVALS), "added": [], "changed": expected_changed}, "Unexpected candidate file/metadata changes")
        if not args.features_only:
            require(generated["entries"]["/etc/build.prop"]["sha256"] == TARGET_PROP_SHA,
                    "Final build.prop content mismatch")
        require(generated["tail_sha256"] == baseline["tail_sha256"], "Unexpected trailing bytes mutation")
        require(generated["image_bytes"] == IMAGE_BYTES, "Candidate image length changed")
        report.update({
            "status": "bounded_recipe_passed_not_v365_release",
            "exact_20261218_B_base_expected": not args.features_only,
            "candidate_sha256": generated["image_sha256"],
            "candidate_bytes": generated["image_bytes"],
            "candidate_entries": generated["entry_count"],
            "candidate_files": generated["file_count"],
            "candidate_directories": generated["directory_count"],
            "source_to_candidate": changes,
            "candidate_to_v365": tree_diff(generated, target) if target is not None else None,
            "tail_unchanged": True,
            "runtime_validated": False,
            "remaining_gap": "The default recipe reproduces the 2026-12-18 PRODUCT_B base identity from locked stock and source rules. It is not a complete five-partition package and does not include runtime validation.",
        })
        exit_code = 0
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        report["originals_unchanged"] = sha256(source) == SOURCE_SHA and (reference is None or sha256(reference) == REFERENCE_SHA)
        if not report["originals_unchanged"]:
            report["status"] = "input_integrity_failure"
            exit_code = 1
        save_json(output / "result.json", report)
        print(json.dumps(report, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())



