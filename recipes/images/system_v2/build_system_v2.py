"""Rebuild the exact probe_usb_v2 SYSTEM base from locked Quest and VRX inputs.

This is an intermediate SYSTEM_B milestone, not the complete 2026-12-18
SYSTEM_B image.  It replays only the source-defined V2 rules:
  * expand the Quest system ext4 filesystem to the pinned V2 geometry;
  * relax the private Quest Composer requirement and add standard Composer 2.3;
  * append ro.apex.updatable=true and enable authenticated USB ADB;
  * install the pinned portable VNDK v30 APEX.

The V152 ART products and V161 watchdogd.rc removal are intentionally outside
this recipe; a later full SYSTEM_B writer must compose them.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
from xml.etree import ElementTree
from zipfile import ZipFile

QUEST_SYSTEM_SHA = "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf"
QUEST_SYSTEM_BYTES = 1178271744
QUEST_VENDOR_SHA = "9566f0befd444d8bfc591d5b40abdee7044fb005d3cd8c9e114ee14599b4fa84"
QUEST_VENDOR_BYTES = 274432000
VRX_SYSTEM_EXT_SHA = "dac890fb750122be346524f3c38d4ed89ed963a7bf3ba01d9921057bc1743dcd"
VRX_SYSTEM_EXT_BYTES = 2040688640
VNDK_SHA = "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a"
VNDK_BYTES = 114774647
TARGET_V2_SHA = "ad596d8e1056a292d38934cef95167c3d3f0b514b1261703db9fbe4710924fb4"
TARGET_V2_BYTES = 1291124736
MATRIX_SHA = "1b84502b151dbc33121db0cd03158e593deabdf342aa6c3ed00cd3cbf78bd4cd"
SYSTEM_PROP_SHA = "8b1145b02f0b7dd2b5036193c1acce6fc41189eb220aeaecd106528c562a603b"
ADB_KEY_SHA = "8fc84871e744be02c1c5e1e970ce8b1eac7649623c5425c98e06485cd6a08677"
LEGACY_COMMAND_LINES_SHA = "6a04203f8fcb2a40e88274809e9cf1273e71f034584f1ff4682aad28db4707f6"
EXT4_PY_SHA = "a416e4d414aaef75214b3c977692275ec0b9351b0a59edcdd90237cfbc52275a"
CRC_EXTENSION_SHA = "15bcc02b5bbab49ec983cef4ccc7d9f42ef1f111935943a8e2b392ed1f8a7e13"
INODE_TIME = "20261116140954"
SUPERBLOCK_TIME = "20261116140955"
INODE_EPOCH = 1794838194

TOOLS = {
    "debugfs.exe": "cb2228400b88b60e685d7ca8815b7f3d7773aeb53f2943586545b66568dd745a",
    "e2fsck.exe": "aadfcfbb1f69e2e4af9980c566f718d34177acb4529a6ae29af4f2f01984f378",
    "resize2fs.exe": "1f4a0b059e8fab833dc618f5f32418c65c5f374bd6d3b1b71d2241555c2d6cab",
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

MATRIX = "/system/etc/vintf/compatibility_matrix.device.xml"
STANDARD = "android.hardware.graphics.composer"
PRIVATE = "vendor.qti.hardware.display.composer"
VNDK_DEST = "/system/apex/com.android.vndk.v30.apex"
VNDK_TEMPLATE = "/system/apex/com.android.vndk.current.apex"
BUILD_PROP = "/system/build.prop"
ADB_KEYS = "/adb_keys"
ADB_KEYS_LABEL = b"u:object_r:adb_keys_file:s0\0"
ADB_PUBLIC_KEY_B64 = (
    "QAAAAFWX7hsDUs9a4JhFgf4Vg553UpBSUh6yOg6UjIuXTdrZG1K+3JdXTqR+ZW2lrdL9nQllxm1ARx5iI9F2TcLaROCyuLayFUj+y+nNoUlGTlE7Qqy+IaS/op/xrcrPaHXJdp1hu+ERdwUNyj09ZYl8jV2baibn+IiAmGBOj+2yXzVZ2R64bRybbVnTnDCpdXjoq0TvRUGluBqFo2bcDyuAoTyA3xY/khSZICwQZ8vr9OUocqiZ3EJzDqsVxxiqklQBlvz0kgTz4F2i+t7y9bQMRxnM0vRjqtkxJIqnB+vR7Pn0C8zUjVoIm6l6GXshYSHqpm5KzQJEDL1NTdPk5pQrDQNRS7PRHNQ+JBkk+x2ikl1E2v5si+gWqCh/9HWjkNwRYS+XV1Wdv+2OL4+86k6SeMDci8juF5nBU0j47cCGqM6rGllUvEqMeP1nxD4qc6YWTbTvZB2WtYehL8g1YN/vQaAXbyzxMZD1iCUu5XNSU0ZUhpW7W7h03B+XukfabqPfU6yOn/doyYDnNUbQ7Jl049ubf5Go/UwnkTJz7u8rA+n+3sOwoLDoqy/wniEhKJwzyRMTCpsRUKhfmse1TtHCqLbJq0oR4pCFVudjQWpahsFeDUjOduA8smqRt2jUk4phkkhcy0eLCc7u6LYpvnkuB0fNvrjYiRMwWPShgbyZxqNFHvYcxQEAAQA="
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def int_value(value: Any) -> int:
    return int(getattr(value, "value", value))


def sha256(path: Path, offset: int = 0) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        stream.seek(offset)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ext4_fingerprint(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*.py")):
        if "__pycache__" not in path.parts:
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verify_pins(
    quest_system: Path,
    quest_vendor: Path,
    vrx_system_ext: Path,
    vndk: Path,
    toolchain: Path,
    ext4_module: Path,
) -> None:
    pins = (
        (quest_system, QUEST_SYSTEM_BYTES, QUEST_SYSTEM_SHA, "Quest system"),
        (quest_vendor, QUEST_VENDOR_BYTES, QUEST_VENDOR_SHA, "Quest vendor"),
        (vrx_system_ext, VRX_SYSTEM_EXT_BYTES, VRX_SYSTEM_EXT_SHA, "VRX system_ext"),
        (vndk, VNDK_BYTES, VNDK_SHA, "VNDK APEX"),
    )
    for path, size, expected, label in pins:
        require(path.is_file(), f"Missing input: {path}")
        require(path.stat().st_size == size, f"Unexpected {label} length: {path}")
        require(sha256(path) == expected, f"{label} SHA256 mismatch: {path}")
    for name, expected in TOOLS.items():
        require(sha256(toolchain / name) == expected, f"Tool SHA256 mismatch: {name}")
    require(ext4_fingerprint(ext4_module) == EXT4_PY_SHA, "Python ext4 reader fingerprint mismatch")
    require(
        sha256(ext4_module / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_EXTENSION_SHA,
        "CRC extension fingerprint mismatch",
    )


def verified_output(directory: Path) -> Path:
    project = Path(__file__).resolve().parents[3]
    allowed = project / "out" / "system_v2"
    candidate = directory.absolute()
    require(candidate != allowed and allowed in candidate.parents, "Output must be a fresh child of out/system_v2")
    for item in [candidate, *candidate.parents]:
        if item == project.parent:
            break
        if item.exists():
            require(not item.is_symlink(), f"Symlink output component is forbidden: {item}")
            attributes = getattr(item.stat(), "st_file_attributes", 0)
            require(not (attributes & 0x400), f"Reparse-point output component is forbidden: {item}")
    require(not candidate.exists(), f"Refusing to overwrite an existing output: {candidate}")
    require(allowed.resolve() in candidate.resolve().parents, "Resolved output escaped out/system_v2")
    return candidate


def inode_attrs(volume: Any, path: str) -> tuple[int, int, int, dict[str, bytes]]:
    inode = volume.inode_at(path)
    linux = inode.osd2.linux2
    uid = int(inode.i_uid) | (int(linux.l_i_uid_high) << 16)
    gid = int(inode.i_gid) | (int(linux.l_i_gid_high) << 16)
    return uid, gid, int_value(inode.i_mode), {
        key: bytes(value) for key, value in inode.xattrs
    }


def adapt_matrix(data: bytes, expected_sha: str | None = MATRIX_SHA) -> bytes:
    parser = ElementTree.XMLParser(target=ElementTree.TreeBuilder(insert_comments=True))
    root = ElementTree.fromstring(data, parser=parser)
    private = [hal for hal in root.findall("hal") if hal.findtext("name") == PRIVATE]
    require(
        len(private) == 1
        and private[0].findtext("version") == "3.0"
        and private[0].get("optional") == "false",
        "Expected Quest private Composer 3.0 requirement",
    )
    require(
        not any(hal.findtext("name") == STANDARD for hal in root.findall("hal")),
        "Quest device matrix already declares standard Composer",
    )
    private[0].set("optional", "true")
    hal = ElementTree.SubElement(root, "hal", format="hidl", optional="false")
    ElementTree.SubElement(hal, "name").text = STANDARD
    ElementTree.SubElement(hal, "version").text = "2.3"
    interface = ElementTree.SubElement(hal, "interface")
    ElementTree.SubElement(interface, "name").text = "IComposer"
    ElementTree.SubElement(interface, "instance").text = "default"
    ElementTree.indent(root, space="    ")
    result = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
    if expected_sha is not None:
        require(digest_bytes(result) == expected_sha, "Generated compatibility matrix identity differs")
    return result


def authorized_adb_key() -> bytes:
    data = ADB_PUBLIC_KEY_B64.encode("ascii") + b" vrx-usb-test\n"
    require(len(base64.b64decode(ADB_PUBLIC_KEY_B64, validate=True)) == 524, "Invalid ADB RSA public key")
    require(digest_bytes(data) == ADB_KEY_SHA, "Authorized ADB key identity differs")
    return data


def adapt_system_build_prop(
    original: bytes,
    expected_sha: str | None = SYSTEM_PROP_SHA,
) -> bytes:
    require(not re.search(rb"(?m)^ro\.apex\.updatable=", original), "Existing APEX mode in Quest build.prop")
    updated = original.rstrip(b"\n") + b"\nro.apex.updatable=true\n"
    old = b"\npersist.sys.usb.config=none\n"
    require(updated.count(old) == 1, "Expected one Quest USB default")
    updated = updated.replace(old, b"\npersist.sys.usb.config=adb\n")
    if expected_sha is not None:
        require(digest_bytes(updated) == expected_sha, "Generated system build.prop identity differs")
    return updated


def legacy_commands(
    matrix_attrs: tuple[int, int, int, dict[str, bytes]],
    prop_attrs: tuple[int, int, int, dict[str, bytes]],
    vndk_attrs: tuple[int, int, int, dict[str, bytes]],
) -> list[str]:
    uid, gid, mode, xattrs = matrix_attrs
    require(set(xattrs) == {"security.selinux"}, "Unexpected matrix xattrs")
    m_uid, m_gid, m_mode, m_xattrs = prop_attrs
    require(set(m_xattrs) == {"security.selinux"}, "Unexpected build.prop xattrs")
    v_uid, v_gid, v_mode, v_xattrs = vndk_attrs
    require(set(v_xattrs) == {"security.selinux"}, "Unexpected VNDK attrs")
    return [
        f"rm {MATRIX}",
        "cd /system/etc/vintf",
        "write matrix.xml compatibility_matrix.device.xml",
        f"set_inode_field {MATRIX} uid {uid}",
        f"set_inode_field {MATRIX} gid {gid}",
        f"set_inode_field {MATRIX} mode 0{mode:o}",
        f"ea_set -f matrix.xml.security.selinux {MATRIX} security.selinux",
        f"rm {BUILD_PROP}",
        "cd /system",
        "write system_build.prop build.prop",
        f"set_inode_field {BUILD_PROP} uid {m_uid}",
        f"set_inode_field {BUILD_PROP} gid {m_gid}",
        f"set_inode_field {BUILD_PROP} mode 0{m_mode:o}",
        f"ea_set -f system_build.prop.security.selinux {BUILD_PROP} security.selinux",
        "cd /",
        "write usb_adbkey.pub adb_keys",
        f"set_inode_field {ADB_KEYS} uid 0",
        f"set_inode_field {ADB_KEYS} gid 0",
        f"set_inode_field {ADB_KEYS} mode 0100644",
        f"ea_set -f usb_adbkey.pub.security.selinux {ADB_KEYS} security.selinux",
        "cd /system/apex",
        "write vndk_v30.apex com.android.vndk.v30.apex",
        f"set_inode_field {VNDK_DEST} uid {v_uid}",
        f"set_inode_field {VNDK_DEST} gid {v_gid}",
        f"set_inode_field {VNDK_DEST} mode 0{v_mode:o}",
        f"ea_set -f vndk_v30.apex.security.selinux {VNDK_DEST} security.selinux",
    ]
def debugfs_commands(
    matrix_attrs: tuple[int, int, int, dict[str, bytes]],
    prop_attrs: tuple[int, int, int, dict[str, bytes]],
    vndk_attrs: tuple[int, int, int, dict[str, bytes]],
) -> list[str]:
    legacy = legacy_commands(matrix_attrs, prop_attrs, vndk_attrs)
    actual = digest_bytes(("\n".join(legacy) + "\n").encode("ascii"))
    require(
        actual == LEGACY_COMMAND_LINES_SHA,
        f"Reconstructed V2 debugfs command sequence differs from the historical script: {actual}",
    )
    return [f"set_current_time {INODE_TIME}", *legacy, f"set_current_time {SUPERBLOCK_TIME}"]


def run_tool(
    arguments: list[str],
    logfile: Path,
    cwd: Path | None = None,
    timeout: int = 300,
    extra_env: dict[str, str] | None = None,
) -> int:
    environment = {**os.environ, "TZ": "UTC"}
    if extra_env:
        environment.update(extra_env)
    result = subprocess.run(
        arguments,
        cwd=cwd,
        capture_output=True,
        timeout=timeout,
        check=False,
        env=environment,
    )
    logfile.write_bytes(result.stdout + result.stderr)
    return result.returncode


def directory_names(volume: Any, path: str) -> set[str]:
    return {
        entry.name_bytes.decode("utf-8")
        for entry, _ in volume.inode_at(path).opendir()
        if entry.name_bytes not in (b".", b"..")
    }


def vndk_inventory(vndk: Path, vrx_system_ext: Path) -> dict[str, Any]:
    """Confirm both architectures expose every VNDK name present on stock VRX."""
    from ext4 import Volume

    with ZipFile(vndk) as package:
        require(
            {"apex_payload.img", "apex_pubkey"}.issubset(package.namelist()),
            "VNDK APEX does not contain the expected payload and public key",
        )
        payload = package.read("apex_payload.img")
    with io.BufferedReader(io.BytesIO(payload)) as payload_stream, vrx_system_ext.open("rb") as stock:
        candidate = Volume(payload_stream, offset=0)
        expected = Volume(stock, offset=0)
        result: dict[str, Any] = {}
        for arch in ("lib", "lib64"):
            stock_names = directory_names(expected, f"/apex/com.android.vndk.v30/{arch}")
            candidate_names = directory_names(candidate, f"/{arch}")
            missing = sorted(stock_names - candidate_names)
            result[arch] = {
                "stock_entries": len(stock_names),
                "candidate_entries": len(candidate_names),
                "missing": missing,
            }
            require(stock_names and candidate_names, f"Missing VNDK directory: {arch}")
            require(not missing, f"Portable VNDK lacks stock {arch} entries: {len(missing)}")
        return result


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "quest-system",
        "quest-vendor",
        "vrx-system-ext",
        "vndk-apex",
        "toolchain",
        "ext4-module",
        "output",
    ):
        parser.add_argument("--" + name, required=True, type=Path)
    return parser.parse_args(argv)


def main() -> int:
    args = parse_arguments()
    quest_system = args.quest_system.resolve()
    quest_vendor = args.quest_vendor.resolve()
    vrx_system_ext = args.vrx_system_ext.resolve()
    vndk = args.vndk_apex.resolve()
    toolchain = args.toolchain.resolve()
    ext4_module = args.ext4_module.resolve()
    output = verified_output(args.output)
    verify_pins(quest_system, quest_vendor, vrx_system_ext, vndk, toolchain, ext4_module)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ext4_module))
    from ext4 import Volume

    output.mkdir(parents=True)
    candidate = output / "system.v2.img"
    report: dict[str, Any] = {
        "status": "running",
        "scope": "probe_usb_v2 SYSTEM intermediate only; not complete SYSTEM_B",
        "deployable": False,
        "full_package_created": False,
        "runtime_validated": False,
        "readback_used_as_build_input": False,
        "input_sha256": QUEST_SYSTEM_SHA,
        "vndk_sha256": VNDK_SHA,
        "target_v2_sha256": TARGET_V2_SHA,
        "target_v2_bytes": TARGET_V2_BYTES,
        "bookkeeping_times_utc": {
            "inode_writes": "2026-11-16T14:09:54Z",
            "superblock_close": "2026-11-16T14:09:55Z",
        },
    }
    exit_code = 1
    try:
        with quest_vendor.open("rb") as stream:
            vendor = Volume(stream, offset=0)
            vendor_prop = vendor.inode_at("/build.prop").open().read()
            require(b"ro.apex.updatable=true" in vendor_prop.splitlines(), "Quest vendor lacks packaged APEX mode")
        inventory = vndk_inventory(vndk, vrx_system_ext)

        with quest_system.open("rb") as stream:
            source_volume = Volume(stream, offset=0)
            block_size = 1024 << int(source_volume.superblock.s_log_block_size)
            blocks = (
                int(source_volume.superblock.s_blocks_count_lo)
                | (int(source_volume.superblock.s_blocks_count_hi) << 32)
            )
            source_fs_bytes = block_size * blocks
            require(source_fs_bytes == 1159589888, "Unexpected Quest system filesystem geometry")
            matrix = adapt_matrix(source_volume.inode_at(MATRIX).open().read())
            matrix_attrs = inode_attrs(source_volume, MATRIX)
            prop = adapt_system_build_prop(source_volume.inode_at(BUILD_PROP).open().read())
            prop_attrs = inode_attrs(source_volume, BUILD_PROP)
            vndk_attrs = inode_attrs(source_volume, VNDK_TEMPLATE)
            require("security.selinux" in vndk_attrs[3], "VNDK template lacks SELinux label")
            try:
                source_volume.inode_at(VNDK_DEST)
                raise RuntimeError("Quest system already contains VNDK v30 destination")
            except FileNotFoundError:
                pass
            try:
                source_volume.inode_at(ADB_KEYS)
                raise RuntimeError("Quest system already contains /adb_keys")
            except FileNotFoundError:
                pass

        with quest_system.open("rb") as source, candidate.open("xb") as target:
            remaining = source_fs_bytes
            while remaining:
                width = min(4 * 1024 * 1024, remaining)
                chunk = source.read(width)
                require(len(chunk) == width, "Truncated Quest system input")
                require(target.write(chunk) == width, "Incomplete system copy")
                remaining -= width
        rc = run_tool([str(toolchain / "e2fsck.exe"), "-fn", str(candidate)], output / "fsck-source.txt")
        require(rc == 0, f"Copied Quest filesystem is not clean: {rc}")
        with candidate.open("r+b") as stream:
            stream.truncate(TARGET_V2_BYTES)
        rc = run_tool(
            [str(toolchain / "resize2fs.exe"), candidate.name],
            output / "resize2fs.log",
            cwd=output,
            extra_env={"E2FSPROGS_FAKE_TIME": str(INODE_EPOCH)},
        )
        require(rc == 0, f"resize2fs failed: {rc}")
        require(candidate.stat().st_size == TARGET_V2_BYTES, "Expanded image length differs")

        (output / "matrix.xml").write_bytes(matrix)
        (output / "matrix.xml.security.selinux").write_bytes(matrix_attrs[3]["security.selinux"])
        (output / "system_build.prop").write_bytes(prop)
        (output / "system_build.prop.security.selinux").write_bytes(prop_attrs[3]["security.selinux"])
        (output / "usb_adbkey.pub").write_bytes(authorized_adb_key())
        (output / "usb_adbkey.pub.security.selinux").write_bytes(ADB_KEYS_LABEL)
        shutil.copyfile(vndk, output / "vndk_v30.apex")
        (output / "vndk_v30.apex.security.selinux").write_bytes(vndk_attrs[3]["security.selinux"])

        commands = debugfs_commands(matrix_attrs, prop_attrs, vndk_attrs)
        command_file = output / "debugfs.txt"
        command_file.write_text("\n".join(commands) + "\n", encoding="ascii")
        rc = run_tool(
            [str(toolchain / "debugfs.exe"), "-w", "-f", command_file.name, candidate.name],
            output / "debugfs.log",
            cwd=output,
        )
        require(rc == 0, f"V2 debugfs failed: {rc}")
        require(sha256(candidate) == TARGET_V2_SHA, "V2 SYSTEM image identity differs")
        rc = run_tool([str(toolchain / "e2fsck.exe"), "-fn", str(candidate)], output / "fsck-candidate.txt")
        report["e2fsck_exit"] = rc
        require(rc == 0, f"Candidate filesystem not clean: e2fsck exit {rc}")
        report.update({
            "status": "exact_probe_usb_v2_system_rebuilt",
            "candidate_sha256": sha256(candidate),
            "candidate_bytes": candidate.stat().st_size,
            "matrix_sha256": MATRIX_SHA,
            "system_build_prop_sha256": SYSTEM_PROP_SHA,
            "adb_key_sha256": ADB_KEY_SHA,
            "vndk_library_inventory": inventory,
            "remaining_gap": (
                "Only the probe_usb_v2 SYSTEM base is rebuilt. Complete SYSTEM_B also needs "
                "V152 services.jar and target-compiled ART/ODEZ artifacts, then V161 watchdogd.rc removal."
            ),
        })
        exit_code = 0
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        report["originals_unchanged"] = (
            sha256(quest_system) == QUEST_SYSTEM_SHA
            and sha256(quest_vendor) == QUEST_VENDOR_SHA
            and sha256(vrx_system_ext) == VRX_SYSTEM_EXT_SHA
            and sha256(vndk) == VNDK_SHA
        )
        if not report["originals_unchanged"]:
            report["status"] = "input_integrity_failure"
            exit_code = 1
        (output / "result.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
