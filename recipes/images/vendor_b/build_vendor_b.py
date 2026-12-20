"""Rebuild the 2026-12-18 VENDOR_B base from locked stock and reviewed rules.

The Quest Pro v74 vendor image is used only to validate provenance of file
labels and context rules.  The generated image starts from the pinned Lenovo
VRX 1154 vendor partition and replays four source-defined ext4 edit stages.
This is an offline base-image recipe: it is not a flash package and does not
validate boot or runtime behavior.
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

SOURCE_SHA = "684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b"
DONOR_SHA = "9566f0befd444d8bfc591d5b40abdee7044fb005d3cd8c9e114ee14599b4fa84"
TARGET_SHA = "03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb"
VRX_STOCK_CONTEXTS_SHA = "c37618bc9b84033df41cbda6896285ef82d79680a5d717a2a2e21bf133faa9f2"
STAGE1_CONTEXTS_SHA = "bddd88d2e043cdbe9ff858f76d7a73851b6632fa143102432f79cd335aa9ee11"
STAGE2_CONTEXTS_SHA = "c7b8c629d8721b4f3ceb22729c1e6bddc00aff3e3a1695ca970c6bc2fa1eba86"
STAGE3_CONTEXTS_SHA = "93d36a492b6252a6eda7c3dc783d560d7075d483a6f84b304226bc51838b39ec"
STAGE1_IMAGE_SHA = "97a8ef83f24327f68046e5c20cdf1da55b2682a8c94b43507e72e77732ad959a"
STAGE2_IMAGE_SHA = "5e2f759f71b0c190ff7ff264bad5f15ab0d2833eeb6e5643244ce74eac439f45"
STAGE3_IMAGE_SHA = "06f096517288d408e2e6c46f2e978710727c1a9c4247e5707616d09c418405a6"
POWEROPT_SOURCE_SHA = "3f4245b034f3c431b75a775dc91fd233bd7da47d23996acaaa60fd0855f71ec9"
IMAGE_BYTES = 874868736
DONOR_BYTES = 274432000
EXT4_PY_SHA = "a416e4d414aaef75214b3c977692275ec0b9351b0a59edcdd90237cfbc52275a"
CRC_EXTENSION_SHA = "15bcc02b5bbab49ec983cef4ccc7d9f42ef1f111935943a8e2b392ed1f8a7e13"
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

CONTEXTS = "/etc/selinux/vendor_file_contexts"
POWEROPT_RC = "/etc/init/poweropt-service.rc"
LABEL_VENDOR_FILE = b"u:object_r:vendor_file:s0\0"
LABEL_VENDOR_CONFIGS = b"u:object_r:vendor_configs_file:s0\0"
LABEL_SAME_PROCESS = b"u:object_r:same_process_hal_file:s0\0"
LABEL_NORDIC = b"u:object_r:vendor_hal_nordic_default_exec:s0\0"

CVP_LIBRARIES = (
    "/lib/libcvp2.so",
    "/lib/libcvp2_hfi.so",
    "/lib64/libcvp2.so",
    "/lib64/libcvp2_hfi.so",
)
NORDIC_SERVICE = "/bin/hw/vendor.kineticsxr.hardware.nordic@1.0-service"
CVP_RULES = (
    rb"/vendor/lib(64)?/libcvp2\.so u:object_r:same_process_hal_file:s0",
    rb"/vendor/lib(64)?/libcvp2_hfi\.so u:object_r:same_process_hal_file:s0",
)
NORDIC_RULE = (
    rb"/vendor/bin/hw/vendor\.kineticsxr\.hardware\.nordic@1\.0-service "
    rb"u:object_r:vendor_hal_nordic_default_exec:s0"
)
OLD_NORDIC_PATTERN = (
    rb"/(vendor|system/vendor)/bin/hw/"
    rb"vendor\.shadowcreator\.hardware\.nordic@1\.0-service"
)
DISPLAYCONFIG_LIBRARIES = (
    "/lib/libdisplayconfig.qti.so",
    "/lib64/libdisplayconfig.qti.so",
)
DISPLAYCONFIG_CONFIG_LIBRARIES = (
    "/lib/vendor.display.config@2.0.so",
    "/lib64/vendor.display.config@2.0.so",
)
DISPLAYCONFIG_RULE = (
    rb"/vendor/lib(64)?/libdisplayconfig\.qti\.so "
    rb"u:object_r:same_process_hal_file:s0"
)
DISPLAYCONFIG_CONFIG_RULE = (
    rb"/vendor/lib(64)?/vendor\.display\.config@2\.0\.so "
    rb"u:object_r:same_process_hal_file:s0"
)

STAGE_TIMES_UTC = {
    "cvp-nordic": "2026-11-17T21:15:17Z",
    "displayconfig-labels": "2026-11-18T02:46:35Z",
    "displayconfig-closure": "2026-11-18T02:55:01Z",
    "poweropt-disabled": "2026-11-19T17:15:25Z",
}
STAGE_TIME_TOKENS = {
    "cvp-nordic": "20261117211517",
    "displayconfig-labels": "20261118024635",
    "displayconfig-closure": "20261118025501",
    "poweropt-disabled": "20261119171525",
}

EXPECTED_CHANGES = {
    **{path: ["xattrs"] for path in CVP_LIBRARIES},
    NORDIC_SERVICE: ["xattrs"],
    **{path: ["xattrs"] for path in DISPLAYCONFIG_LIBRARIES},
    **{path: ["xattrs"] for path in DISPLAYCONFIG_CONFIG_LIBRARIES},
    CONTEXTS: ["sha256", "size"],
    POWEROPT_RC: ["sha256", "size"],
}


def require(condition: bool, message: str) -> None:
    """Fail closed on unmet preconditions instead of publishing a false match."""
    if not condition:
        raise RuntimeError(message)


def int_value(value: Any) -> int:
    """Normalize ctypes-backed enum fields returned by the ext4 reader."""
    return int(getattr(value, "value", value))


def sha256(path: Path, offset: int = 0) -> str:
    """Hash one local file or its trailing range without modifying it."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        stream.seek(offset)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ext4_fingerprint(directory: Path) -> str:
    """Pin the exact local Python reader and bundled Python dependencies."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*.py")):
        if "__pycache__" not in path.parts:
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verify_pins(
    source: Path,
    donor: Path,
    reference: Path | None,
    toolchain: Path,
    ext4_module: Path,
) -> None:
    """Validate exact inputs and tools before copying or mutating any image."""
    for path, size, expected, label in (
        (source, IMAGE_BYTES, SOURCE_SHA, "source"),
        (donor, DONOR_BYTES, DONOR_SHA, "donor"),
    ):
        require(path.is_file(), f"Missing input: {path}")
        require(path.stat().st_size == size, f"Unexpected {label} image length: {path}")
        require(sha256(path) == expected, f"{label.capitalize()} SHA256 mismatch: {path}")
    if reference is not None:
        require(reference.is_file(), f"Missing reference: {reference}")
        require(reference.stat().st_size == IMAGE_BYTES, "Unexpected reference image length")
        require(sha256(reference) == TARGET_SHA, "Reference is not the pinned 2026-12-18 VENDOR_B base")
    for name, expected in TOOLS.items():
        require(sha256(toolchain / name) == expected, f"Tool SHA256 mismatch: {name}")
    require(ext4_fingerprint(ext4_module) == EXT4_PY_SHA, "Python ext4 reader fingerprint mismatch")
    require(
        sha256(ext4_module / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_EXTENSION_SHA,
        "CRC extension fingerprint mismatch",
    )


def verified_output(directory: Path) -> Path:
    """Allow fresh build directories only below this project's out/vendor_b."""
    project = Path(__file__).resolve().parents[3]
    allowed = project / "out" / "vendor_b"
    candidate = directory.absolute()
    require(candidate != allowed and allowed in candidate.parents, "Output must be a fresh child of out/vendor_b")
    for item in [candidate, *candidate.parents]:
        if item == project.parent:
            break
        if item.exists():
            require(not item.is_symlink(), f"Symlink output component is forbidden: {item}")
            attributes = getattr(item.stat(), "st_file_attributes", 0)
            require(not (attributes & 0x400), f"Reparse-point output component is forbidden: {item}")
    require(not candidate.exists(), f"Refusing to overwrite an existing output: {candidate}")
    require(allowed.resolve() in candidate.resolve().parents, "Resolved output escaped out/vendor_b")
    return candidate


def save_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_file(volume: Any, path: str) -> bytes:
    return volume.inode_at(path).open().read()


def inode_attrs(volume: Any, path: str) -> tuple[int, int, int, dict[str, bytes]]:
    inode = volume.inode_at(path)
    linux = inode.osd2.linux2
    uid = int(inode.i_uid) | (int(linux.l_i_uid_high) << 16)
    gid = int(inode.i_gid) | (int(linux.l_i_gid_high) << 16)
    return uid, gid, int_value(inode.i_mode), {
        key: bytes(value) for key, value in inode.xattrs
    }


def normalize_context_lines(data: bytes) -> set[bytes]:
    return {b" ".join(line.split()) for line in data.splitlines() if line.strip()}


def append_context_rules(parent: bytes, rules: tuple[bytes, ...], expected_sha: str | None = None) -> bytes:
    """Append a new context block while preserving all inherited stock bytes."""
    contents = parent.rstrip() + b"\n\n" + b"\n".join(rules) + b"\n"
    if expected_sha is not None:
        require(digest_bytes(contents) == expected_sha, f"Context stage identity mismatch: {expected_sha}")
    return contents


def validate_transition_sources(source_volume: Any, donor_volume: Any) -> None:
    """Validate donor rule provenance and original stock transition/policy context."""
    donor_contexts = read_file(donor_volume, CONTEXTS)
    donor_lines = normalize_context_lines(donor_contexts)
    for rule in CVP_RULES:
        require(b" ".join(rule.split()) in donor_lines, "Quest donor does not declare the expected CVP label rule")
    for path in (*DISPLAYCONFIG_LIBRARIES, *DISPLAYCONFIG_CONFIG_LIBRARIES):
        _, _, _, attrs = inode_attrs(donor_volume, path)
        require(attrs.get("security.selinux") == LABEL_SAME_PROCESS,
                f"Unexpected donor DisplayConfig label: {path}")

    contexts = read_file(source_volume, CONTEXTS)
    require(digest_bytes(contexts) == VRX_STOCK_CONTEXTS_SHA, "Unexpected stock vendor_file_contexts")
    require(len(contexts) == 79485, "Unexpected stock vendor_file_contexts length")
    stock_lines = normalize_context_lines(contexts)
    expected_old_nordic = b" ".join(OLD_NORDIC_PATTERN.split()) + b" " + LABEL_NORDIC.rstrip(b"\0")
    require(expected_old_nordic in stock_lines, "Original Nordic executable label is missing")
    for rule in (*CVP_RULES, NORDIC_RULE, DISPLAYCONFIG_RULE, DISPLAYCONFIG_CONFIG_RULE):
        require(b" ".join(rule.split()) not in stock_lines, "Stock vendor already contains a reviewed context rule")

    policy = read_file(source_volume, "/etc/selinux/vendor_sepolicy.cil")
    transition = b"(typetransition init_30_0 vendor_hal_nordic_default_exec process vendor_hal_nordic_default)"
    require(transition in policy.splitlines(), "Original Nordic service transition is missing")
    manifest = read_file(
        source_volume,
        "/etc/vintf/manifest/manifest_vendor.kineticsxr.hardware.nordic.xml",
    )
    require(
        b"<name>vendor.kineticsxr.hardware.nordic</name>" in manifest,
        "Original KineticsXR provider declaration is missing",
    )

    for path in (*CVP_LIBRARIES, NORDIC_SERVICE, *DISPLAYCONFIG_LIBRARIES,
                 *DISPLAYCONFIG_CONFIG_LIBRARIES):
        _, _, _, attrs = inode_attrs(source_volume, path)
        require(attrs.get("security.selinux") == LABEL_VENDOR_FILE,
                f"Unexpected original stock file label: {path}")


def poweropt_replacement(
    original: bytes,
    expected_sha: str | None = POWEROPT_SOURCE_SHA,
) -> bytes:
    """Disable only the optional poweropt init service on the stock init file."""
    service = (
        b"service poweropt-service /vendor/bin/poweropt-service\n"
        b"    class main\n"
        b"    user root\n"
        b"    group system\n"
    )
    require(original.count(service) == 1, "Unexpected stock poweropt init definition")
    require(b"\n    disabled\n" not in original, "Poweropt service is already disabled")
    replacement = original.replace(
        service,
        service
        + b"    # The 1154 images do not contain PowerFeatureConfig.xml; keep the\n"
        + b"    # optional stock binary available for diagnosis without a boot retry loop.\n"
        + b"    disabled\n",
    )
    if expected_sha is not None:
        require(digest_bytes(replacement) == expected_sha, "Poweropt replacement content identity differs")
    return replacement


def stage_commands(
    stage: str,
    contexts: bytes | None = None,
    poweropt: bytes | None = None,
) -> list[str]:
    """Return the exact ordered debugfs commands for one reviewed stage."""
    stamp = STAGE_TIME_TOKENS[stage]
    if stage == "cvp-nordic":
        return [
            f"set_current_time {stamp}",
            "ea_set -f cvp.security.selinux /lib/libcvp2.so security.selinux",
            "ea_set -f cvp.security.selinux /lib/libcvp2_hfi.so security.selinux",
            "ea_set -f cvp.security.selinux /lib64/libcvp2.so security.selinux",
            "ea_set -f cvp.security.selinux /lib64/libcvp2_hfi.so security.selinux",
            f"ea_set -f nordic.security.selinux {NORDIC_SERVICE} security.selinux",
            f"rm {CONTEXTS}",
            "cd /etc/selinux",
            "write vendor_file_contexts vendor_file_contexts",
            f"set_inode_field {CONTEXTS} uid 0",
            f"set_inode_field {CONTEXTS} gid 0",
            f"set_inode_field {CONTEXTS} mode 0100644",
            f"ea_set -f vendor_file_contexts.security.selinux {CONTEXTS} security.selinux",
        ]
    if stage == "displayconfig-labels":
        return [
            f"set_current_time {stamp}",
            "ea_set -f displayconfig.security.selinux /lib/libdisplayconfig.qti.so security.selinux",
            "ea_set -f displayconfig.security.selinux /lib64/libdisplayconfig.qti.so security.selinux",
            f"rm {CONTEXTS}",
            "cd /etc/selinux",
            "write vendor_file_contexts vendor_file_contexts",
            f"set_inode_field {CONTEXTS} uid 0",
            f"set_inode_field {CONTEXTS} gid 0",
            f"set_inode_field {CONTEXTS} mode 0100644",
            f"ea_set -f vendor_file_contexts.security.selinux {CONTEXTS} security.selinux",
        ]
    if stage == "displayconfig-closure":
        return [
            f"set_current_time {stamp}",
            "ea_set -f displayconfig.security.selinux /lib/vendor.display.config@2.0.so security.selinux",
            "ea_set -f displayconfig.security.selinux /lib64/vendor.display.config@2.0.so security.selinux",
            f"rm {CONTEXTS}",
            "cd /etc/selinux",
            "write vendor_file_contexts vendor_file_contexts",
            f"set_inode_field {CONTEXTS} uid 0",
            f"set_inode_field {CONTEXTS} gid 0",
            f"set_inode_field {CONTEXTS} mode 0100644",
            f"ea_set -f vendor_file_contexts.security.selinux {CONTEXTS} security.selinux",
        ]
    if stage == "poweropt-disabled":
        return [
            f"set_current_time {stamp}",
            f"rm {POWEROPT_RC}",
            "cd /etc/init",
            "write source_0 poweropt-service.rc",
            f"set_inode_field {POWEROPT_RC} uid 0",
            f"set_inode_field {POWEROPT_RC} gid 0",
            f"set_inode_field {POWEROPT_RC} mode 0100644",
            f"ea_set -f source_0.security.selinux {POWEROPT_RC} security.selinux",
        ]
    raise ValueError(f"Unknown stage: {stage}")


def run_tool(arguments: list[str], logfile: Path, cwd: Path | None = None, timeout: int = 120) -> int:
    """Run a pinned local filesystem tool with deterministic UTC time."""
    result = subprocess.run(
        arguments,
        cwd=cwd,
        capture_output=True,
        timeout=timeout,
        check=False,
        env={**os.environ, "TZ": "UTC"},
    )
    logfile.write_bytes(result.stdout + result.stderr)
    return result.returncode


def run_stage(
    stage: str,
    candidate: Path,
    work: Path,
    toolchain: Path,
    commands: list[str],
    expected_image_sha: str,
) -> dict:
    """Check the filesystem and record the stage digest for comparison."""
    command_file = work / "vendor.debugfs.txt"
    command_file.write_text("\n".join(commands) + "\n", encoding="ascii")
    rc = run_tool(
        [str(toolchain / "debugfs.exe"), "-w", "-f", command_file.name, str(candidate)],
        work / "debugfs.log",
        cwd=work,
    )
    require(rc == 0, f"{stage} debugfs failed: {rc}")
    actual = sha256(candidate)
    rc = run_tool(
        [str(toolchain / "e2fsck.exe"), "-fn", str(candidate)],
        work / "e2fsck.log",
        cwd=work,
    )
    require(rc == 0, f"{stage} e2fsck failed: {rc}")
    return {"image_sha256": actual, "matches_historical_image": actual == expected_image_sha}


def snapshot(image: Path) -> dict[str, Any]:
    """Read every reachable path, content hash and permission/xattr record."""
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
                    row["sha256"] = digest_bytes(data)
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
    """Compare names, content, ownership, mode, link count and xattrs."""
    before, after = left["entries"], right["entries"]
    return {
        "removed": sorted(before.keys() - after.keys()),
        "added": sorted(after.keys() - before.keys()),
        "changed": {
            path: sorted(
                key
                for key in before[path].keys() | after[path].keys()
                if before[path].get(key) != after[path].get(key)
            )
            for path in sorted(before.keys() & after.keys())
            if before[path] != after[path]
        },
    }


def files_byte_equal(left: Path, right: Path) -> bool:
    """Compare two images directly in bounded chunks without using either as input."""
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as a, right.open("rb") as b:
        while True:
            chunk_a = a.read(4 * 1024 * 1024)
            chunk_b = b.read(4 * 1024 * 1024)
            if chunk_a != chunk_b:
                return False
            if not chunk_a:
                return True


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "donor", "toolchain", "ext4-module", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--reference", type=Path, help="Optional 2026-12-18 B-base comparison only")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_arguments()
    source = args.source.resolve()
    donor = args.donor.resolve()
    reference = args.reference.resolve() if args.reference is not None else None
    toolchain = args.toolchain.resolve()
    ext4_module = args.ext4_module.resolve()
    output = verified_output(args.output)
    verify_pins(source, donor, reference, toolchain, ext4_module)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ext4_module))
    from ext4 import Volume

    output.mkdir(parents=True)
    candidate = output / "vendor.candidate.img"
    report: dict[str, Any] = {
        "status": "running",
        "partition": "vendor_b",
        "scope": "Offline reconstruction of the 2026-12-18 VENDOR_B base only",
        "deployable": False,
        "full_package_created": False,
        "runtime_validated": False,
        "readback_used_as_build_input": False,
        "input_sha256": SOURCE_SHA,
        "donor_sha256": DONOR_SHA,
        "target_sha256": TARGET_SHA,
        "reference_sha256": TARGET_SHA if reference is not None else None,
        "reference_compared": reference is not None,
        "tool_sha256": TOOLS,
        "stage_times_utc": STAGE_TIMES_UTC,
        "stages": [],
        "comparison_fields": [
            "path",
            "type",
            "content_sha256",
            "size",
            "uid",
            "gid",
            "mode",
            "links",
            "xattrs",
        ],
        "comparison_exclusions": [
            "timestamps",
            "inode_number",
            "extent_placement",
            "free_space",
            "superblock_bookkeeping",
        ],
    }
    exit_code = 1
    try:
        with source.open("rb") as source_stream, donor.open("rb") as donor_stream:
            validate_transition_sources(
                Volume(source_stream, offset=0),
                Volume(donor_stream, offset=0),
            )

        baseline = snapshot(source)
        target = snapshot(reference) if reference is not None else None
        save_json(output / "source-tree.json", baseline)
        if target is not None:
            save_json(output / "reference-tree.json", target)
        rc = run_tool([str(toolchain / "e2fsck.exe"), "-fn", str(source)], output / "fsck-source.txt")
        require(rc == 0, f"Original filesystem not clean: e2fsck exit {rc}")
        shutil.copyfile(source, candidate)
        require(sha256(candidate) == SOURCE_SHA, "Fresh copy hash mismatch")

        # Stage 1: restore donor CVP labels and the original Nordic service domain.
        with candidate.open("rb") as stream:
            volume = Volume(stream, offset=0)
            contexts = read_file(volume, CONTEXTS)
            require(digest_bytes(contexts) == VRX_STOCK_CONTEXTS_SHA, "Stage 1 parent context differs")
            uid, gid, mode, attrs = inode_attrs(volume, CONTEXTS)
            require((uid, gid, mode) == (0, 0, 0o100644), "Unexpected context file metadata")
            require(attrs.get("security.selinux") == LABEL_VENDOR_CONFIGS,
                    "Unexpected context file SELinux label")
        stage1_contexts = append_context_rules(
            contexts,
            (*CVP_RULES, NORDIC_RULE),
            STAGE1_CONTEXTS_SHA,
        )
        stage1 = output / "cvp-nordic"
        stage1.mkdir()
        (stage1 / "cvp.security.selinux").write_bytes(LABEL_SAME_PROCESS)
        (stage1 / "nordic.security.selinux").write_bytes(LABEL_NORDIC)
        (stage1 / "vendor_file_contexts").write_bytes(stage1_contexts)
        (stage1 / "vendor_file_contexts.security.selinux").write_bytes(LABEL_VENDOR_CONFIGS)
        identity = run_stage("cvp-nordic", candidate, stage1, toolchain,
                  stage_commands("cvp-nordic"), STAGE1_IMAGE_SHA)
        report["stages"].append({
            "name": "cvp-nordic",
            "time_utc": STAGE_TIMES_UTC["cvp-nordic"],
            **identity,
            "contexts_sha256": STAGE1_CONTEXTS_SHA,
        })

        # Stage 2: label both architectures of libdisplayconfig.qti.so.
        with candidate.open("rb") as stream:
            volume = Volume(stream, offset=0)
            contexts = read_file(volume, CONTEXTS)
            require(digest_bytes(contexts) == STAGE1_CONTEXTS_SHA, "Stage 2 parent context differs")
            for path in DISPLAYCONFIG_LIBRARIES:
                _, _, _, attrs = inode_attrs(volume, path)
                require(attrs.get("security.selinux") == LABEL_VENDOR_FILE,
                        f"Stage 2 library was already relabeled: {path}")
        stage2_contexts = append_context_rules(contexts, (DISPLAYCONFIG_RULE,), STAGE2_CONTEXTS_SHA)
        stage2 = output / "displayconfig-labels"
        stage2.mkdir()
        (stage2 / "displayconfig.security.selinux").write_bytes(LABEL_SAME_PROCESS)
        (stage2 / "vendor_file_contexts").write_bytes(stage2_contexts)
        (stage2 / "vendor_file_contexts.security.selinux").write_bytes(LABEL_VENDOR_CONFIGS)
        identity = run_stage("displayconfig-labels", candidate, stage2, toolchain,
                  stage_commands("displayconfig-labels"), STAGE2_IMAGE_SHA)
        report["stages"].append({
            "name": "displayconfig-labels",
            "time_utc": STAGE_TIMES_UTC["displayconfig-labels"],
            **identity,
            "contexts_sha256": STAGE2_CONTEXTS_SHA,
        })

        # Stage 3: complete the private SPHAL dependency closure.
        with candidate.open("rb") as stream:
            volume = Volume(stream, offset=0)
            contexts = read_file(volume, CONTEXTS)
            require(digest_bytes(contexts) == STAGE2_CONTEXTS_SHA, "Stage 3 parent context differs")
            for path in DISPLAYCONFIG_CONFIG_LIBRARIES:
                _, _, _, attrs = inode_attrs(volume, path)
                require(attrs.get("security.selinux") == LABEL_VENDOR_FILE,
                        f"Stage 3 library was already relabeled: {path}")
        stage3_contexts = append_context_rules(
            contexts,
            (DISPLAYCONFIG_CONFIG_RULE,),
            STAGE3_CONTEXTS_SHA,
        )
        stage3 = output / "displayconfig-closure"
        stage3.mkdir()
        (stage3 / "displayconfig.security.selinux").write_bytes(LABEL_SAME_PROCESS)
        (stage3 / "vendor_file_contexts").write_bytes(stage3_contexts)
        (stage3 / "vendor_file_contexts.security.selinux").write_bytes(LABEL_VENDOR_CONFIGS)
        identity = run_stage("displayconfig-closure", candidate, stage3, toolchain,
                  stage_commands("displayconfig-closure"), STAGE3_IMAGE_SHA)
        report["stages"].append({
            "name": "displayconfig-closure",
            "time_utc": STAGE_TIMES_UTC["displayconfig-closure"],
            **identity,
            "contexts_sha256": STAGE3_CONTEXTS_SHA,
        })

        # Stage 4: disable only the optional Qualcomm poweropt init service.
        with candidate.open("rb") as stream:
            volume = Volume(stream, offset=0)
            original_rc = read_file(volume, POWEROPT_RC)
            uid, gid, mode, attrs = inode_attrs(volume, POWEROPT_RC)
            require((uid, gid, mode) == (0, 0, 0o100644), "Unexpected poweropt RC metadata")
            require(attrs.get("security.selinux") == LABEL_VENDOR_CONFIGS,
                    "Unexpected poweropt RC SELinux label")
        replacement_rc = poweropt_replacement(original_rc)
        require(len(replacement_rc) == 662, "Unexpected poweropt replacement length")
        stage4 = output / "poweropt-disabled"
        stage4.mkdir()
        (stage4 / "source_0").write_bytes(replacement_rc)
        (stage4 / "source_0.security.selinux").write_bytes(LABEL_VENDOR_CONFIGS)
        identity = run_stage("poweropt-disabled", candidate, stage4, toolchain,
                  stage_commands("poweropt-disabled"), TARGET_SHA)
        report["e2fsck_exit"] = 0
        report["stages"].append({
            "name": "poweropt-disabled",
            "time_utc": STAGE_TIMES_UTC["poweropt-disabled"],
            **identity,
            "poweropt_rc_sha256": POWEROPT_SOURCE_SHA,
        })

        generated = snapshot(candidate)
        save_json(output / "candidate-tree.json", generated)
        changes = tree_diff(baseline, generated)
        require(
            changes == {"removed": [], "added": [], "changed": EXPECTED_CHANGES},
            "Unexpected candidate file, metadata or xattr changes",
        )
        require(generated["tail_sha256"] == baseline["tail_sha256"], "Unexpected trailing bytes mutation")
        require(generated["image_bytes"] == IMAGE_BYTES, "Candidate image length changed")
        preserved_paths = (
            *CVP_LIBRARIES,
            NORDIC_SERVICE,
            *DISPLAYCONFIG_LIBRARIES,
            *DISPLAYCONFIG_CONFIG_LIBRARIES,
        )
        preserved = {
            path: generated["entries"][path]["sha256"]
            for path in preserved_paths
        }
        for path in preserved_paths:
            require(preserved[path] == baseline["entries"][path]["sha256"],
                    f"Unexpected binary content change: {path}")
        report.update({
            "status": "vendor_b_built",
            "matches_historical_image": generated["image_sha256"] == TARGET_SHA,
            "candidate_sha256": generated["image_sha256"],
            "candidate_bytes": generated["image_bytes"],
            "candidate_entries": generated["entry_count"],
            "candidate_files": generated["file_count"],
            "candidate_directories": generated["directory_count"],
            "source_to_candidate": changes,
            "expected_changes": EXPECTED_CHANGES,
            "preserved_binary_contents": preserved,
            "candidate_to_reference": tree_diff(generated, target) if target is not None else None,
            "reference_byte_equal": files_byte_equal(candidate, reference) if reference is not None else None,
            "tail_unchanged": True,
            "remaining_gap": (
                "This closes only the 2026-12-18 VENDOR_B base image. "
                "It does not cover COW/runtime state, other B partitions, A/B/super, "
                "a flash package, or real-device functional validation."
            ),
        })
        exit_code = 0
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        report["originals_unchanged"] = (
            sha256(source) == SOURCE_SHA
            and sha256(donor) == DONOR_SHA
            and (reference is None or sha256(reference) == TARGET_SHA)
        )
        if not report["originals_unchanged"]:
            report["status"] = "input_integrity_failure"
            exit_code = 1
        save_json(output / "result.json", report)
        print(json.dumps(report, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
