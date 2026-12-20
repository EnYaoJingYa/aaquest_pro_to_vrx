"""Build the ODM_B image from locked inputs.

The build starts from the pinned Lenovo VRX 1154 ODM, recreates the historical
64 MiB V7 filesystem, grows it to 80 MiB, and replays the source-defined ODM
members in their reviewed order.  Final binaries are compiled from checked-in
sources.  Intermediate versions that no longer exist in the final filesystem
are represented only by deterministic sparse-layout carriers so the ext4 block
allocator follows the historical sequence; no historical image is ever a build
input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from typing import Any, NamedTuple


ROOT = Path(__file__).resolve().parents[3]
POLICY_DIR = ROOT / "src/odm/policy"
SSC_DIR = ROOT / "src/odm/ssc_imu_temperature"
IMAGE_BYTES = 83_886_080
TARGET_SHA = "eeebc0c84703662648f1e67e7ac2425f333fd6e42d08563193d597f798422fb5"
STOCK_ODM_SHA = "233f4a61f860706d98b489dcc8dae5ac210f975b48e55146185a34746edba17d"
STOCK_ODM_BYTES = 1_167_360
QUEST_ODM_SHA = "cdd0593c60aa8a204a27ef3d9a7cdd1baf3e68942230cd8b95d924e638661a7e"
QUEST_ODM_BYTES = 73_330_688
QUEST_VENDOR_SHA = "9566f0befd444d8bfc591d5b40abdee7044fb005d3cd8c9e114ee14599b4fa84"
QUEST_VENDOR_BYTES = 274_432_000
QUEST_SYSTEM_SHA = "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf"
QUEST_SYSTEM_BYTES = 1_178_271_744
VRX_PERSIST_SHA = "163d60cc37470d5d2a8969fd17f8e7a06a0fb9c74b48863a9e3f42d87ee49c5b"
VRX_PERSIST_BYTES = 33_554_432
VNDK_SHA = "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a"
VNDK_BYTES = 114_774_647
HEADERS_SHA = "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab"
HEADERS_BYTES = 6_261_357
EXT4_PY_SHA = "a416e4d414aaef75214b3c977692275ec0b9351b0a59edcdd90237cfbc52275a"
CRC_EXTENSION_SHA = "15bcc02b5bbab49ec983cef4ccc7d9f42ef1f111935943a8e2b392ed1f8a7e13"
TOOLS = {
    "debugfs.exe": "cb2228400b88b60e685d7ca8815b7f3d7773aeb53f2943586545b66568dd745a",
    "e2fsck.exe": "aadfcfbb1f69e2e4af9980c566f718d34177acb4529a6ae29af4f2f01984f378",
    "mke2fs.exe": "331db8437a30d2fde2c0e49572ab413832dc907e2a902f21720be81cdae68d42",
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
COMPONENT_SHA = {
    "clocks": ("49094ba24d4591cbb15a510437d00afa37baca4c7766b5bdcd19b6506857f710", 73_088),
    "session": ("426104b6f468468ed39c135400e58085a0506c7700309117a92abee47cf14cab", 593_008),
    "helper": ("576efbfce3de24cf8f765c3b34d232073cb25323a2423f6070a3966754b0a745", 72_832),
    "qvr": ("0d8099f3a46042f1f602cd518b058a95d62756576c86bab4545e6f8dcde18c70", 682_432),
    "ssc": ("0c8fc80dd78afa019e9622c569273136082d726d33a2c31757f38c16aa414592", 77_208),
    "apex": ("afb5d246c900e68ac9ff12e24f78b0b0e982d31921c251d24f9b408e9e053fb9", 72_380_744),
}
LAYOUT_APEX = {
    "v10": (68_186_440, 1_356, "ae0019609d0f0489a68672813087a0dc2899cdd5799d34496d5d65c9bc1e0cca"),
    "perf": (68_186_440, 1_355, "a35e5982d68826613753fce3ec13b30cbefc42d0ce073903aca70fd2f7d18bcc"),
    "scene": (72_380_744, 578, "aef8d8777fb5a32cc115b81c135efcca07b14f74aaf0322cc2873327d00f61e2"),
    "mesh": (72_380_744, 386, "f8af2d86bfccf6e64ecb792557025dbe8e63ad21ddf426909f8e275342ae4ac0"),
    "frame": (72_380_744, 385, "fbf63dda6c07c2ba7029a128a24fb07697cb6994e33bb04f1c8c70b8ee008635"),
}
POLICY_SHA = {
    "clocks": "58afd7c7cf6f2a8c8339118b4c51ffea102f110d973042024dac6fdbed937e42",
    "qvr": "4b9e57811338da4154b9cc34badf1c924c660d133c4386bbe7b79dd27d4bc4dd",
    "bridge": "8b1f563a427191798b7ce9c1885b52db26cea9f8d1fdd7d8a7757d993f53f53b",
    "publish": "0e000591ce55c897a9c47beba6cdaca0ca2e31047eef644efce00b8d97ae3531",
    "mount": "9f7592f14768ef98ade8d2aa18b97f52cfad536e88af60840328715578cf01fb",
    "supervised": "e33366cbdbed4f0ade460ea7224d323fa059ec268167c63f568c2917b72d3409",
    "vsync": "f20d26b349762c8015c79952413bd02fbec093eadb3ca352eef9b578b8983f1b",
    "allocfd": "bfcd6775c33006056190af13c179ac9088e58a5378c75995091d60cae048043b",
    "mapper": "59143c13187b22480ba0398a6791a66cae61fe8e2dba00fe873aef2378c7227e",
    "sensor": "4eeed5a0eeb43fc59ed197fde648758a9c1a1fa1e2dde9b1785707ba934b36a4",
    "platform": "765d7bbadab7b82ef79cede5a7fd0a1160e645198db63e326d4de0c4b42b0e64",
    "ssc": "3d9f6f672dbee1b4634924ecd4de0ccc2efaea56a4112a3126c1936893561d2b",
    "interactive": "cf2d39b1b73b11c332341c048da56886c828a5d7b49107cb1854a73d456c0fe2",
    "ssc_binder": "e4d83ea82b6d868c248a5784a16014b86241dad43393f53fd6d53b83b919eaa8",
    "helper": "b9427fe4a913dd0ffa7c76772f823990c26335060f8c1bcaf558e01955e4e195",
}
POLICY_SHA["v297"] = "6ff81fecc7e13a949391313d71e86e3e75a78d544cdb94b9d11631ca7b00e70b"

CONTEXT_SHA = {
    "clocks": "3f6b28ddee3820a8191aa7cdab6301a5090b8cc78ce4e346c4221539982bf032",
    "qvr": "c13277554808ecd25c8bf8eca6d830bea9e156907ea4e6177834f291ef559107",
    "native_refresh": "05ba0c7764b682468c08362efb3642420a60df84928ce2cb89110872f9efe7f6",
    "hexagon_client": "1fb6accb5186fa415a1c1cc330f93d3f58fb70180ab6257d56abcaf981af8821",
    "hexagon_dsp": "cddedad2c4c8f91e87f65cdd7459009f36f81fcd94317ec1af97af089a50a545",
    "ssc": "f1be04013fa7d102c85f949ca50ecb233bee487a4c09caabdbdde8dd4c54a726",
    "session": "d0d8f8c5f8da3ed46f363b415a6d7f7b1ac161cb20fdcef9bf1711072399c3d8",
    "helper": "72098704bedc0bcf978b6f9115e34523ee71a5ff722d9280d19ca7554a694817",
}
BUILD_PROP_SHA = {
    "stock": "309e380afda650f29b3c820af288b5256414714a29e12e7ebc851dce139ee636",
    "native_refresh": "b1aa2100e075e93941285be73a663647ae111839c48a3d6352685281ce73db9a",
    "optics": "00eceeb63086f8b18f3ade328b1b872ddc303ab43d417d22dab16e2e6466a975",
    "v331": "9d150e2817bd539e8f8213d2f857fac04fe55118be059a34ea72860f3f99944c",
}
POLICY_FRAGMENTS = {
    "bridge": (
        b"\n(allow vrx_qvr_pose_probe servicemanager_30_0 (binder (call transfer)))\n"
        b"(allow vrx_qvr_pose_probe memorybroker_service (service_manager (find)))\n"
        b"(allow vrx_qvr_pose_probe tracking_service (service_manager (find)))\n"
        b"(allow vrx_qvr_pose_probe system_server_30_0 (binder (call transfer)))\n"
        b"(allow system_server_30_0 vrx_qvr_pose_probe (binder (call transfer)))\n"
        b"(allow vrx_qvr_pose_probe system_server_30_0 (fd (use)))\n"
    ),
    "publish": b"\n(allow vrx_qvr_pose_probe debug_prop_30_0 (file (read getattr map open)))\n",
    "mount": (
        b"\n(optional vrx_tracking_mount_signal\n"
        b"    (allow vrx_qvr_pose_probe vrx_head_mount_prop (file (read getattr map open))))\n"
    ),
    "supervised": b"\n(allow vrx_qvr_pose_probe vrx_qvr_pose_probe_exec (file (execute_no_trans)))\n",
    "vsync": (
        b"\n(type vrx_panel_vsync)\n(roletype object_r vrx_panel_vsync)\n"
        b"(typeattributeset fs_type (vrx_panel_vsync))\n"
        b"(typeattributeset sysfs_type (vrx_panel_vsync))\n"
        b"(genfscon sysfs /devices/platform/soc/ae00000.qcom,mdss_mdp/drm/card0/sde-crtc-0/"
        b"vsync_event (u object_r vrx_panel_vsync ((s0) (s0))))\n"
        b"(allow priv_app vrx_panel_vsync (file (getattr open read)))\n"
    ),
    "allocfd": b"\n(allow vrx_qvr_pose_probe hal_graphics_allocator_default (fd (use)))\n",
    "mapper": (
        b"\n(allow vrx_qvr_pose_probe hwservicemanager_prop (file (read getattr map open)))\n"
        b"(allow vrx_qvr_pose_probe hwservicemanager_30_0 (binder (call transfer)))\n"
        b"(allow hwservicemanager_30_0 vrx_qvr_pose_probe (binder (call transfer)))\n"
        b"(allow hwservicemanager_30_0 vrx_qvr_pose_probe (dir (search)))\n"
        b"(allow hwservicemanager_30_0 vrx_qvr_pose_probe (file (read map open)))\n"
        b"(allow hwservicemanager_30_0 vrx_qvr_pose_probe (process (getattr)))\n"
        b"(allow vrx_qvr_pose_probe hal_graphics_mapper_hwservice (hwservice_manager (find)))\n"
    ),
    "interactive": b"\n(allow vrx_qvr_pose_probe power_service (service_manager (find)))\n",
}
SENSOR_PROPERTY_EXT = (
    "(typeattributeset hal_sensors_client (calibrationserver trackingserver))\n"
    "(type vendor_oculus_prop)\n"
    "(roletype object_r vendor_oculus_prop)\n"
    "(typeattributeset property_type (vendor_oculus_prop))\n"
    "(typeattributeset vendor_property_type (vendor_oculus_prop))\n"
    "(typeattributeset vendor_public_property_type (vendor_oculus_prop))\n"
    "(allow calibrationserver vendor_oculus_prop (file (read getattr map open)))\n"
    "(allow trackingserver vendor_oculus_prop (file (read getattr map open)))\n"
    "(allow vendor_init vendor_oculus_prop (property_service (set)))\n"
    "(allow vendor_init vendor_oculus_prop (file (read getattr map open)))\n"
).encode("ascii")
DISPLAY_CLIENTS = ("dumpstate", "priv_app", "trackingfidelityservice", "trackingserver", "vrdevicemanagerserver")
SENSOR_CLIENTS = (
    "bootanim", "charger", "dumpstate", "system_server", "calibrationserver", "cam2_bridge",
    "cameramuxmodeservice", "mrsystemservice", "sensorproxy", "trackingfidelityservice", "trackingserver",
)
SENSORLOCK_CLIENTS = ("dumpstate", "system_app", "system_server", "trackingfidelityservice")


class FileOp(NamedTuple):
    path: str
    data: bytes
    meta: tuple[int, int, int, dict[str, bytes]]
    epoch: int


class DirOp(NamedTuple):
    path: str
    meta: tuple[int, int, int, dict[str, bytes]]
    epoch: int


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def attrs(mode: int, label: str) -> tuple[int, int, int, dict[str, bytes]]:
    return 0, 0, mode, {"security.selinux": f"u:object_r:{label}:s0\0".encode("ascii")}


def metadata(ino: Any) -> tuple[int, int, int, dict[str, bytes]]:
    return (
        int(ino.i_uid),
        int(ino.i_gid),
        int(getattr(ino.i_mode, "value", ino.i_mode)),
        {
            (key if isinstance(key, str) else key.decode("ascii")): bytes(value)
            for key, value in ino.xattrs
        },
    )


def ext4_fingerprint(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*.py")):
        if "__pycache__" not in path.parts:
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def check_regular_input(path: Path, size: int, expected: str, name: str) -> None:
    require(path.is_file(), f"Missing {name}: {path}")
    require(path.stat().st_size == size, f"{name} size mismatch")
    require(sha_file(path) == expected, f"{name} SHA-256 mismatch")


def verified_output(directory: Path) -> Path:
    allowed = ROOT / "out" / "odm_b"
    candidate = directory.absolute()
    require(candidate != allowed and allowed in candidate.parents,
            "Output must be a fresh child of out/odm_b")
    for item in [candidate, *candidate.parents]:
        if item == ROOT.parent:
            break
        if item.exists():
            require(not item.is_symlink(), f"Symlink output component: {item}")
            require(not (getattr(item.stat(), "st_file_attributes", 0) & 0x400),
                    f"Reparse-point output component: {item}")
    require(not candidate.exists(), f"Refusing to overwrite existing output: {candidate}")
    require(allowed.resolve() in candidate.resolve().parents, "Resolved output escaped out/odm_b")
    return candidate


def verify_pins(args: argparse.Namespace) -> None:
    checks = [
        ("stock ODM", args.source, STOCK_ODM_BYTES, STOCK_ODM_SHA),
        ("Quest ODM", args.quest_odm, QUEST_ODM_BYTES, QUEST_ODM_SHA),
        ("Quest vendor", args.quest_vendor, QUEST_VENDOR_BYTES, QUEST_VENDOR_SHA),
        ("Quest system", args.quest_system, QUEST_SYSTEM_BYTES, QUEST_SYSTEM_SHA),
        ("VRX persist", args.vrx_persist, VRX_PERSIST_BYTES, VRX_PERSIST_SHA),
        ("VNDK30 APEX", args.vndk_apex, VNDK_BYTES, VNDK_SHA),
        ("AOSP headers", args.headers, HEADERS_BYTES, HEADERS_SHA),
    ]
    for label, path, size, expected in checks:
        check_regular_input(path, size, expected, label)
    for name, expected in TOOLS.items():
        check_regular_input(args.toolchain / name, (args.toolchain / name).stat().st_size if (args.toolchain / name).is_file() else -1, expected, f"ext4 tool {name}")
    require(ext4_fingerprint(args.ext4_module) == EXT4_PY_SHA, "Python ext4 reader fingerprint mismatch")
    require(
        sha_file(args.ext4_module / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_EXTENSION_SHA,
        "CRC extension fingerprint mismatch",
    )
    sdk = args.sdk_root.resolve()
    require(
        (sdk / "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe").is_file()
        and (sdk / "build-tools/35.0.0/aidl.exe").is_file()
        and (sdk / "build-tools/35.0.0/zipalign.exe").is_file(),
        "Android SDK is missing NDK 27.3 or Build Tools 35.0.0",
    )


def run_component(command: list[str], log_path: Path, cwd: Path, timeout: int = 1200) -> None:
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "TZ": "UTC",
    }
    result = subprocess.run(
        command, cwd=cwd, env=env, capture_output=True, timeout=timeout,
        check=False, stdin=subprocess.DEVNULL,
    )
    log_path.write_bytes(result.stdout + result.stderr)
    require(result.returncode == 0, f"Component build failed ({result.returncode}), see {log_path.name}")


def load_ext4(ext4_module: Path):
    if str(ext4_module) not in sys.path:
        sys.path.insert(0, str(ext4_module))
    from ext4 import Volume
    return Volume


def build_policy(Volume) -> dict[str, bytes]:
    def read(name: str) -> bytes:
        return (POLICY_DIR / name).read_bytes()

    def check(key: str, data: bytes) -> bytes:
        require(sha_bytes(data) == POLICY_SHA[key], f"Policy generation mismatch: {key}")
        return data

    out: dict[str, bytes] = {}
    p = read("vrx_clock_report.cil").replace(b"vrx_clock_report", b"vrx_clocks_hal") + b"\n" + read("vrx_clocks_hal.cil")
    out["clocks"] = check("clocks", p)
    p = p.rstrip() + b"\n\n" + read("vrx_qvr_pose_probe.cil")
    out["qvr"] = check("qvr", p)
    for key in ("bridge", "publish", "mount", "supervised"):
        p = p.rstrip() + b"\n" + POLICY_FRAGMENTS[key]
        out[key] = check(key, p)
    p = p.rstrip() + b"\n" + POLICY_FRAGMENTS["vsync"]
    out["vsync"] = check("vsync", p)
    for key in ("allocfd", "mapper"):
        p = p.rstrip() + b"\n" + POLICY_FRAGMENTS[key]
        out[key] = check(key, p)
    discovery = [
        "(type hal_oculus_sensors_hwservice)",
        "(roletype object_r hal_oculus_sensors_hwservice)",
        "(typeattributeset hwservice_manager_type (hal_oculus_sensors_hwservice))",
    ]
    discovery += [
        f"(allow {client} hal_oculus_sensors_hwservice (hwservice_manager (find)))"
        for client in ("calibrationserver", "sensorproxy", "trackingfidelityservice", "trackingserver")
    ]
    p = p.rstrip() + b"\n\n" + ("\n".join(discovery) + "\n").encode("ascii")
    out["sensor"] = check("sensor", p)
    p = p.rstrip() + b"\n\n" + SENSOR_PROPERTY_EXT
    platform_lines = [
        "(type hal_oculus_display_hwservice)",
        "(roletype object_r hal_oculus_display_hwservice)",
        "(typeattributeset hwservice_manager_type (hal_oculus_display_hwservice))",
        f"(typeattributeset hal_oculus_display_client ({' '.join(DISPLAY_CLIENTS)}))",
        "(allow hal_oculus_display_client hal_oculus_display_hwservice (hwservice_manager (find)))",
        f"(typeattributeset hal_oculus_sensors_client ({' '.join(SENSOR_CLIENTS)}))",
        "(allow hal_oculus_sensors_client hal_oculus_sensors_hwservice (hwservice_manager (find)))",
        f"(typeattributeset hal_sensorlock_client ({' '.join(SENSORLOCK_CLIENTS)}))",
        "(allow hal_sensorlock_client hal_sensorlock_service (service_manager (find)))",
    ]
    p += ("\n".join(platform_lines) + "\n").encode("ascii")
    out["platform"] = check("platform", p)
    p = p.rstrip() + b"\n\n" + read("vrx_ssc_imu_temperature.cil")
    out["ssc"] = check("ssc", p)
    p = p.rstrip() + b"\n" + POLICY_FRAGMENTS["interactive"]
    out["interactive"] = check("interactive", p)
    p = p.rstrip() + b"\n\n" + (SSC_DIR / "vrx_ssc_imu_temperature_binder.cil").read_bytes()
    out["ssc_binder"] = check("ssc_binder", p)
    p = p.rstrip() + b"\n\n" + read("vrx_controller_head_helper_odm.cil")
    out["helper"] = check("helper", p)
    p = p.rstrip() + b"\n\n" + read("vrx_controller_head_helper_odm_v297.cil")
    out["v297"] = check("v297", p)
    return out


def carrier(size: int, zero_blocks: tuple[int, ...] = ()) -> bytes:
    logical_blocks = (size + 4095) // 4096
    data = bytearray(b"A" * size)
    for block in zero_blocks:
        if not 0 <= block < logical_blocks:
            raise ValueError(f"Carrier zero block out of range: {block}")
        start = block * 4096
        data[start:min(size, start + 4096)] = b"\0" * (min(size, start + 4096) - start)
    return bytes(data)


def set_properties(data: bytes, updates: dict[str, str], comment: str) -> bytes:
    """Replace existing keys or append missing keys without shell tools."""
    lines = data.decode("ascii").splitlines()
    pending = dict(updates)
    result_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in pending:
                result_lines.append(f"{key}={pending.pop(key)}")
                continue
        result_lines.append(line)
    if pending:
        if result_lines and result_lines[-1]:
            result_lines.append("")
        result_lines.append(f"# {comment}")
        result_lines.extend(f"{key}={value}" for key, value in pending.items())
    return ("\n".join(result_lines).rstrip("\n") + "\n").encode("ascii")


def metadata_commands(batch: list[str], stage: Path, path: str, meta: tuple) -> None:
    uid, gid, mode, xattrs = meta
    batch.extend([
        f"set_inode_field {path} uid {uid}",
        f"set_inode_field {path} gid {gid}",
        f"set_inode_field {path} mode 0{mode:o}",
    ])
    for key in sorted(xattrs):
        sidecar = stage / (path.strip("/").replace("/", "_") + ".security.selinux")
        sidecar.write_bytes(xattrs[key])
        batch.append(f"ea_set -f {sidecar.name} {path} {key}")


def install_commands(batch: list[str], source: Path, dest: str, meta: tuple) -> None:
    uid, gid, mode, xattrs = meta
    parent = dest.rsplit("/", 1)[0] or "/"
    name = dest.rsplit("/", 1)[1]
    batch.extend([
        f"cd {parent}",
        f"write {source.name} {name}",
        f"set_inode_field {dest} uid {uid}",
        f"set_inode_field {dest} gid {gid}",
        f"set_inode_field {dest} mode 0{mode:o}",
    ])
    for key in sorted(xattrs):
        sidecar = source.with_name(source.name + "." + key)
        sidecar.write_bytes(xattrs[key])
        batch.append(f"ea_set -f {sidecar.name} {dest} {key}")


def pin_times(batch: list[str], path: str, epoch: int) -> None:
    for field in ("mtime", "ctime", "atime", "crtime"):
        batch.append(f"set_inode_field {path} {field} @{epoch}")


def run_debugfs(
    image: Path,
    stage: Path,
    toolchain: Path,
    commands: list[str],
    name: str,
    logs: Path,
    fake_epoch: int | None = None,
) -> None:
    script = stage / f"{name}.debugfs.txt"
    script.write_text("\n".join(commands) + "\n", encoding="ascii")
    env = {**os.environ, "TZ": "UTC"}
    if fake_epoch is not None:
        env["E2FSPROGS_FAKE_TIME"] = str(fake_epoch)
    result = subprocess.run(
        [str(toolchain / "debugfs.exe"), "-w", "-f", script.name, str(image)],
        cwd=stage, env=env, capture_output=True, check=False, timeout=900,
    )
    (logs / f"{name}.debugfs.log").write_bytes(result.stdout + result.stderr)
    require(result.returncode == 0, f"debugfs failed at {name}: {result.returncode}")


def apply_ops(
    image: Path,
    stage: Path,
    toolchain: Path,
    logs: Path,
    name: str,
    ops: list[DirOp | FileOp],
    Volume,
    fake_epoch: int | None = None,
    pre_removes: list[str] | None = None,
) -> None:
    cmds: list[str] = []
    for path in pre_removes or []:
        cmds.append(f"rm {path}")
    with image.open("rb") as stream:
        volume = Volume(stream, offset=0)
        existing: set[str] = set()
        for op in ops:
            try:
                volume.inode_at(op.path)
                existing.add(op.path)
            except FileNotFoundError:
                pass
    for index, op in enumerate(ops):
        if isinstance(op, DirOp):
            cmds.append(f"mkdir {op.path}")
            metadata_commands(cmds, stage, op.path, op.meta)
            pin_times(cmds, op.path, op.epoch)
            continue
        source = stage / f"{name}_{index}"
        source.write_bytes(op.data)
        if op.path in existing and op.path not in (pre_removes or []):
            cmds.append(f"rm {op.path}")
        install_commands(cmds, source, op.path, op.meta)
        pin_times(cmds, op.path, op.epoch)
    if cmds:
        run_debugfs(image, stage, toolchain, cmds, name, logs, fake_epoch)


def image_has_path(image: Path, path: str, Volume) -> bool:
    with image.open("rb") as stream:
        try:
            Volume(stream, offset=0).inode_at(path)
            return True
        except FileNotFoundError:
            return False


def read_image_member(image: Path, path: str, Volume) -> tuple[bytes, tuple]:
    with image.open("rb") as stream:
        volume = Volume(stream, offset=0)
        inode = volume.inode_at(path)
        return inode.open().read(), metadata(inode)


def zero_mask_identity(data: bytes) -> tuple[int, str]:
    zero = 0
    mask = bytearray()
    for offset in range(0, len(data), 4096):
        block = data[offset:offset + 4096]
        is_zero = block == b"\0" * len(block)
        mask.append(1 if is_zero else 0)
        zero += int(is_zero)
    return zero, sha_bytes(bytes(mask))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "source", "quest-odm", "quest-vendor", "quest-system", "vrx-persist", "vrx-dtbo-a", "vrx-dtbo-b",
        "vndk-apex", "headers", "runtime-keys", "toolchain", "ext4-module",
        "sdk-root", "output",
    ):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--reference", type=Path, help="Optional 2026-12-18 ODM_B comparison only")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    for attr in (
        "source", "quest_odm", "quest_vendor", "quest_system", "vrx_persist", "vrx_dtbo_a", "vrx_dtbo_b",
        "vndk_apex", "headers", "runtime_keys", "toolchain", "ext4_module",
        "sdk_root",
    ):
        setattr(args, attr, getattr(args, attr).resolve())
    args.output = verified_output(args.output)
    reference = args.reference.resolve() if args.reference is not None else None
    verify_pins(args)
    if reference is not None:
        check_regular_input(reference, IMAGE_BYTES, TARGET_SHA, "2026-12-18 ODM_B reference")

    Volume = load_ext4(args.ext4_module)
    output = args.output
    output.mkdir(parents=True)
    work = output / "work"
    work.mkdir()
    stage = work / "stage"
    stage.mkdir()
    logs = work / "logs"
    logs.mkdir()
    components = work / "components"
    components.mkdir()
    token = hashlib.sha256(str(output).encode("utf-8")).hexdigest()[:10]

    report: dict[str, Any] = {
        "status": "running",
        "partition": "odm_b",
        "scope": "Exact 2026-12-18 B-slot ODM_B base image; no device, no flash package",
        "deployable": False,
        "device_access": False,
        "full_package_created": False,
        "readback_used_as_build_input": False,
        "target_sha256": TARGET_SHA,
        "target_bytes": IMAGE_BYTES,
        "reference_compared": reference is not None,
        "stages": [],
        "component_builds": {},
    }
    exit_code = 1
    candidate = work / "odm.img"
    final_image = output / "odm.img"
    try:
        # Build all final source-defined components into ignored output directories.
        apex_dir = ROOT / "out/odm_apex" / f"odm-b-{token}"
        clocks_run = f"clocks-local-b-{token}"
        session_run = f"controller-session-local-b-{token}"
        helper_run = f"head-b-{token}"
        apex_command = [
            sys.executable, "-I", "-B", "recipes/images/odm_apex/build_xr_apex.py",
            "--quest-odm", str(args.quest_odm),
            "--vrx-dtbo-a", str(args.vrx_dtbo_a),
            "--vrx-dtbo-b", str(args.vrx_dtbo_b),
            "--vrx-persist", str(args.vrx_persist),
            "--runtime-keys", str(args.runtime_keys),
            "--toolchain", str(args.toolchain),
            "--ext4-module", str(args.ext4_module),
            "--sdk-root", str(args.sdk_root),
            "--output", str(apex_dir),
            "--layout-apexes",
        ]
        run_component(apex_command, logs / "component-apex.log", ROOT, timeout=1800)
        run_component(
            [sys.executable, "-I", "-B", "src/odm/clocks/build_clocks.py", "--run-name", clocks_run],
            logs / "component-clocks.log", ROOT,
        )
        run_component(
            [sys.executable, "-I", "-B", "src/odm/controller_session/build_controller_session.py",
             "--run-name", session_run],
            logs / "component-session.log", ROOT,
        )
        run_component(
            [
                sys.executable, "-I", "-B", "src/odm/build_controller_head_helper.py",
                "--llvm-bin", str(ROOT / "toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64/bin"),
                "--headers", str(args.headers),
                "--vndk", str(args.vndk_apex),
                "--quest-system", str(args.quest_system),
                "--debugfs", str(args.toolchain / "debugfs.exe"),
                "--vrx-persist", str(args.vrx_persist),
                "--run-name", helper_run,
            ],
            logs / "component-helper.log", ROOT,
        )
        qvr_out = components / "qvr-pose"
        run_component(
            [
                sys.executable, "-I", "-B", "src/odm/qvr_pose_probe/build_qvr_pose_probe.py",
                "--vrx-persist", str(args.vrx_persist),
                "--ext4-module", str(args.ext4_module),
                "--sdk-root", str(args.sdk_root),
                "--output", str(qvr_out),
            ],
            logs / "component-qvr-pose.log", ROOT,
        )
        ssc_out = components / "ssc-imu-temperature"
        run_component(
            [
                sys.executable, "-I", "-B", "src/odm/ssc_imu_temperature/build_ssc_imu_temperature.py",
                "--sdk-root", str(args.sdk_root),
                "--output", str(ssc_out),
            ],
            logs / "component-ssc-temperature.log", ROOT,
        )
        component_paths = {
            "clocks": ROOT / "out/odm" / clocks_run / "vrx-clocks-hal",
            "session": ROOT / "out/odm" / session_run / "vrx-controller-session",
            "helper": ROOT / "out/odm" / helper_run / "vrx-controller-head-helper",
            "qvr": qvr_out / "vrx-qvr-pose-probe",
            "ssc": ssc_out / "vrx-ssc-imu-temperature",
            "apex": apex_dir / "com.meta.xr.apex",
        }
        for name, path in component_paths.items():
            if name == "helper":
                receipt = json.loads(path.with_name("verification.json").read_text("utf8"))
                require(receipt["status"] == "factory_head_built" and
                        receipt["factory_config_sha256"] == "32083a4105dbd6fd5fdb29aad997da9773c0756c7405b212085b2c822344cb29",
                        "Invalid factory head build")
                expected_sha, expected_bytes = receipt["sha256"], receipt["bytes"]
            elif name == "apex":
                receipt = json.loads((apex_dir / "result.json").read_text("utf8"))
                require(receipt["status"] == "vrx_timed_apex_built" and receipt["originals_unchanged"]
                        and receipt["bytes"] == 72_380_744, "Incomplete XR APEX build")
                expected_sha, expected_bytes = receipt["sha256"], receipt["bytes"]
                report["compositor_timing"] = receipt["compositor_timing"]
            else:
                expected_sha, expected_bytes = COMPONENT_SHA[name]
            require(path.is_file(), f"Missing component output: {name}")
            require(path.stat().st_size == expected_bytes, f"{name} length mismatch")
            require(sha_file(path) == expected_sha, f"{name} hash mismatch")
            report["component_builds"][name] = {
                "path": str(path.relative_to(ROOT).as_posix()),
                "bytes": expected_bytes,
                "sha256": expected_sha,
            }
        layout_data: dict[str, bytes] = {}
        for name, (expected_bytes, expected_zeroes, expected_mask) in LAYOUT_APEX.items():
            path = apex_dir / "work/layout_apexes" / name / "com.meta.xr.apex"
            require(path.is_file(), f"Missing layout APEX: {name}")
            data = path.read_bytes()
            require(len(data) == expected_bytes, f"Layout APEX length mismatch: {name}")
            zeroes, mask = zero_mask_identity(data)
            require(zeroes == expected_zeroes and mask == expected_mask,
                    f"Layout APEX sparse-block identity mismatch: {name}")
            layout_data[name] = data
        final_apex = component_paths["apex"].read_bytes()
        policies = build_policy(Volume)

        # V7: recreate the locked VRX 1154 ODM and install the Quest runtime entries.
        with args.source.open("rb") as stream:
            stock = Volume(stream, offset=0)
            uuid = bytes(stock.superblock.s_uuid).hex()
            uuid_text = f"{uuid[:8]}-{uuid[8:12]}-{uuid[12:16]}-{uuid[16:20]}-{uuid[20:32]}"
            order: list[str] = []
            pending = [("/", stock.root)]
            while pending:
                path, inode = pending.pop()
                order.append(path)
                if (int(getattr(inode.i_mode, "value", inode.i_mode)) >> 12) == 4:
                    children = []
                    for entry, _ in inode.opendir():
                        name = entry.name_bytes
                        if name in (b".", b"..") or int(entry.inode) == 0:
                            continue
                        children.append((path.rstrip("/") + "/" + name.decode("utf-8"), stock.inodes[int(entry.inode)]))
                    pending.extend(reversed(children))
            entries = {}
            for path in order:
                inode = stock.inode_at(path)
                kind = "directory" if (int(getattr(inode.i_mode, "value", inode.i_mode)) >> 12) == 4 else "file"
                entries[path] = (kind, metadata(inode))
        mke_env = {**os.environ, "TZ": "UTC", "E2FSPROGS_FAKE_TIME": "1794845363"}
        result = subprocess.run(
            [
                str(args.toolchain / "mke2fs.exe"), "-t", "ext4", "-b", "4096", "-I", "256",
                "-N", "256", "-m", "0", "-U", uuid_text,
                "-E", "hash_seed=1dd65311-c22a-489f-b945-2d365e938529",
                "-L", "odm", "-M", "/odm", "-O", "^has_journal,^64bit,^metadata_csum",
                candidate.name, "16384",
            ],
            cwd=work, env=mke_env, capture_output=True, check=False, timeout=300,
        )
        (logs / "v7.mke2fs.log").write_bytes(result.stdout + result.stderr)
        require(result.returncode == 0, "mke2fs V7 failed")
        cmds: list[str] = []
        with args.source.open("rb") as stream:
            stock = Volume(stream, offset=0)
            for path in order:
                kind, meta = entries[path]
                epoch = 1794845363 if path in {
                    "/", "/lost+found", "/etc", "/etc/NOTICE.xml.gz", "/etc/build.prop",
                    "/etc/fs_config_dirs", "/etc/fs_config_files", "/etc/group",
                } else 1794845364
                if path == "/":
                    metadata_commands(cmds, stage, path, meta)
                elif kind == "directory":
                    if path != "/lost+found":
                        cmds.append(f"mkdir {path}")
                    metadata_commands(cmds, stage, path, meta)
                    pin_times(cmds, path, epoch)
                else:
                    source = stage / ("v7_" + path.strip("/").replace("/", "_"))
                    source.write_bytes(stock.inode_at(path).open().read())
                    install_commands(cmds, source, path, meta)
                    pin_times(cmds, path, epoch)
        run_debugfs(candidate, stage, args.toolchain, cmds, "v7-stock", logs)
        cmds = []
        with args.quest_odm.open("rb") as stream:
            donor = Volume(stream, offset=0)
            for path in ("/apex", "/etc/permissions", "/etc/openxr", "/etc/openxr/1"):
                cmds.append(f"mkdir {path}")
                metadata_commands(cmds, stage, path, metadata(donor.inode_at(path)))
                pin_times(cmds, path, 1794845364)
            for path in (
                "/apex/com.meta.xr.apex",
                "/etc/permissions/privapp-permissions-com.meta.xr.xml",
                "/etc/thread_priority.cfg",
            ):
                source = stage / ("quest_" + path.rsplit("/", 1)[1])
                source.write_bytes(donor.inode_at(path).open().read())
                install_commands(cmds, source, path, metadata(donor.inode_at(path)))
                pin_times(cmds, path, 1794845364)
            links = {
                "/etc/openxr/1/active_runtime.aarch64.json": "/apex/com.meta.xr/active_runtime.aarch64.json",
                "/etc/openxr/1/active_runtime.armv7a-vfp.json": "/apex/com.meta.xr/active_runtime.armv7a-vfp.json",
            }
            for path, target in links.items():
                cmds.append(f"symlink {path} {target}")
                metadata_commands(cmds, stage, path, metadata(donor.inode_at(path)))
                pin_times(cmds, path, 1794845364)
        run_debugfs(candidate, stage, args.toolchain, cmds, "v7-donor", logs)
        report["stages"].append({"name": "v7-base", "epoch": 1794845364})

        # Grow to 80 MiB at the final V10 build time (V8/V9/V10 rebuild from V7).
        grow_env = {**os.environ, "TZ": "UTC", "E2FSPROGS_FAKE_TIME": "1794847788"}
        result = subprocess.run(
            [str(args.toolchain / "e2fsck.exe"), "-fy", "-E", "unshare_blocks", candidate.name],
            cwd=work, env=grow_env, capture_output=True, check=False, timeout=300,
        )
        (logs / "v8-grow-e2fsck.log").write_bytes(result.stdout + result.stderr)
        require(result.returncode in (0, 1), "V8 unshare_blocks failed")
        with candidate.open("r+b") as stream:
            stream.truncate(IMAGE_BYTES)
        result = subprocess.run(
            [str(args.toolchain / "resize2fs.exe"), candidate.name],
            cwd=work, env=grow_env, capture_output=True, check=False, timeout=300,
        )
        (logs / "v8-resize2fs.log").write_bytes(result.stdout + result.stderr)
        require(result.returncode == 0, "V8 resize2fs failed")

        def write_apex(data: bytes, epoch: int, name: str) -> None:
            apply_ops(
                candidate, stage, args.toolchain, logs, name,
                [FileOp("/apex/com.meta.xr.apex", data, attrs(0o100644, "vendor_apex_file"), epoch)],
                Volume, epoch,
            )

        write_apex(layout_data["v10"], 1794847789, "apex-v10")
        report["stages"].append({"name": "apex-v10", "epoch": 1794847789, "bytes": len(layout_data["v10"])})

        # Clocks HAL.
        ops: list[DirOp | FileOp] = [
            DirOp("/bin", attrs(0o040755, "vendor_file"), 1794851121),
            DirOp("/bin/hw", attrs(0o040755, "vendor_file"), 1794851121),
            DirOp("/lib64", attrs(0o040755, "vendor_file"), 1794851121),
            DirOp("/etc/init", attrs(0o040755, "vendor_configs_file"), 1794851121),
            DirOp("/etc/vintf", attrs(0o040755, "vendor_configs_file"), 1794851121),
        ]
        clock_lib, clock_lib_meta = read_image_member(
            args.quest_odm, "/lib64/vendor.oculus.hardware.clocks@1.0.so", Volume
        )
        clocks_rc = (
            "service vrx-clocks-hal /odm/bin/hw/vrx-clocks-hal\n"
            "    class hal\n"
            "    user system\n"
            "    group system\n"
            "    interface vendor.oculus.hardware.clocks@1.0::IClocks default\n"
            "    restart_period 10\n"
        ).encode("ascii")
        clocks_vintf = (
            '<manifest version="1.0" type="device">\n'
            '    <hal format="hidl">\n'
            '        <name>vendor.oculus.hardware.clocks</name>\n'
            '        <transport>hwbinder</transport>\n'
            '        <fqname>@1.0::IClocks/default</fqname>\n'
            '    </hal>\n'
            '</manifest>\n'
        ).encode("ascii")
        contexts_clocks = b"/odm/bin/hw/vrx-clocks-hal u:object_r:vrx_clocks_hal_exec:s0\n"
        require(sha_bytes(contexts_clocks) == CONTEXT_SHA["clocks"], "Clock context identity differs")
        ops += [
            FileOp("/bin/hw/vrx-clocks-hal", component_paths["clocks"].read_bytes(),
                   attrs(0o100755, "vrx_clocks_hal_exec"), 1794851121),
            FileOp("/lib64/vendor.oculus.hardware.clocks@1.0.so", clock_lib, clock_lib_meta, 1794851121),
            FileOp("/etc/init/vrx-clocks-hal.rc", clocks_rc, attrs(0o100644, "vendor_configs_file"), 1794851121),
            FileOp("/etc/vintf/manifest.xml", clocks_vintf, attrs(0o100644, "vendor_configs_file"), 1794851121),
            FileOp("/etc/selinux/odm_sepolicy.cil", policies["clocks"], attrs(0o100644, "sepolicy_file"), 1794851121),
            FileOp("/etc/selinux/odm_file_contexts", contexts_clocks,
                   attrs(0o100644, "vendor_configs_file"), 1794851121),
        ]
        apply_ops(candidate, stage, args.toolchain, logs, "clocks-hal", ops, Volume, 1794851121)
        report["stages"].append({"name": "clocks-hal", "epoch": 1794851121})

        write_apex(layout_data["perf"], 1794851764, "apex-perf")
        contexts_qvr = contexts_clocks.rstrip() + (
            b"\n/odm/bin/vrx-qvr-pose-probe u:object_r:vrx_qvr_pose_probe_exec:s0\n"
        )
        require(sha_bytes(contexts_qvr) == CONTEXT_SHA["qvr"], "QVR context identity differs")
        pose_meta = attrs(0o100755, "vrx_qvr_pose_probe_exec")
        config_meta = attrs(0o100644, "vendor_configs_file")
        sepolicy_meta = attrs(0o100644, "sepolicy_file")
        contexts_meta = attrs(0o100644, "vendor_configs_file")
        apply_ops(
            candidate, stage, args.toolchain, logs, "qvr-init",
            [
                FileOp("/bin/vrx-qvr-pose-probe", carrier(450_400, (70,)), pose_meta, 1794857520),
                FileOp("/etc/init/vrx-qvr-pose-probe.rc", carrier(238), config_meta, 1794857520),
                FileOp("/etc/selinux/odm_sepolicy.cil", policies["qvr"], sepolicy_meta, 1794857520),
                FileOp("/etc/selinux/odm_file_contexts", contexts_qvr, contexts_meta, 1794857520),
            ],
            Volume, 1794857520,
        )
        report["stages"].append({"name": "qvr-init", "epoch": 1794857520})

        write_apex(layout_data["scene"], 1794858601, "apex-scene")
        apply_ops(
            candidate, stage, args.toolchain, logs, "faceeye",
            [
                FileOp("/bin/vrx-qvr-pose-probe", carrier(454_192, (71,)), pose_meta, 1794878921),
                FileOp("/etc/init/vrx-qvr-pose-probe.rc", carrier(228), config_meta, 1794878921),
            ],
            Volume, 1794878921,
        )
        write_apex(layout_data["mesh"], 1794880119, "apex-mesh")
        write_apex(layout_data["frame"], 1794881796, "apex-frame")
        report["stages"] += [
            {"name": "apex-scene", "epoch": 1794858601},
            {"name": "pose-faceeye", "epoch": 1794878921},
            {"name": "apex-mesh", "epoch": 1794880119},
            {"name": "apex-frame", "epoch": 1794881796},
        ]

        def qvr_update(
            name: str,
            epoch: int,
            pose: tuple[int, tuple[int, ...]] | None = None,
            rc_size: int | None = None,
            policy_key: str | None = None,
        ) -> None:
            ops: list[DirOp | FileOp] = []
            if pose is not None:
                ops.append(FileOp("/bin/vrx-qvr-pose-probe", carrier(pose[0], pose[1]), pose_meta, epoch))
            if rc_size is not None:
                ops.append(FileOp("/etc/init/vrx-qvr-pose-probe.rc", carrier(rc_size), config_meta, epoch))
            if policy_key is not None:
                ops.append(FileOp("/etc/selinux/odm_sepolicy.cil", policies[policy_key], sepolicy_meta, epoch))
            apply_ops(candidate, stage, args.toolchain, logs, name, ops, Volume, epoch)
            report["stages"].append({"name": name, "epoch": epoch})

        qvr_update("qvr-v024-rc", 1794888468, rc_size=500)
        qvr_update("qvr-reference-pose", 1794889597, pose=(600_352, (92,)))
        qvr_update("qvr-meta-broker", 1794926279, pose=(627_888, (97,)), policy_key="bridge")
        qvr_update("qvr-meta-live", 1794927533, pose=(632_840, (98,)), rc_size=479, policy_key="publish")
        qvr_update("qvr-meta-reopen", 1794927908, pose=(633_032, (98,)))
        qvr_update("qvr-native-mount", 1794930011, pose=(633_088, (98,)), rc_size=578, policy_key="mount")
        qvr_update("qvr-supervised", 1794930747, pose=(634_384, (98,)), rc_size=225, policy_key="supervised")
        qvr_update("qvr-head-persistent", 1794932948, pose=(636_224, (98,)), rc_size=224)
        qvr_update("qvr-native-vsync", 1794934303, policy_key="vsync")
        qvr_update("qvr-camera-allocfd", 1794941650, pose=(648_968, (101,)), rc_size=471, policy_key="allocfd")
        qvr_update("qvr-camera-mapper", 1794942033, pose=(648_968, (101,)), rc_size=471, policy_key="mapper")

        hw_initial = (
            b"vendor.oculus.hardware.sensors::ICameraProvider "
            b"u:object_r:hal_oculus_sensors_hwservice:s0\n"
            b"vendor.oculus.hardware.sensors::IImu "
            b"u:object_r:hal_oculus_sensors_hwservice:s0\n"
            b"vendor.oculus.hardware.sensors::IMag "
            b"u:object_r:hal_oculus_sensors_hwservice:s0\n"
        )
        apply_ops(
            candidate, stage, args.toolchain, logs, "meta-sensor-discovery",
            [
                FileOp("/etc/selinux/odm_sepolicy.cil", policies["sensor"], sepolicy_meta, 1794943854),
                FileOp("/etc/selinux/odm_hwservice_contexts", hw_initial,
                       attrs(0o100644, "vendor_configs_file"), 1794943854),
            ],
            Volume, 1794943854,
        )
        report["stages"].append({"name": "meta-sensor-discovery", "epoch": 1794943854})
        qvr_update("qvr-camera-planes", 1794946040, pose=(657_064, (102, 103)), rc_size=471)

        hw_platform = hw_initial + (
            b"vendor.oculus.hardware.graphics.composer::IComposer "
            b"u:object_r:hal_oculus_display_hwservice:s0\n"
            b"vendor.oculus.hardware.sensors::IFlickerSensor "
            b"u:object_r:hal_oculus_sensors_hwservice:s0\n"
        )
        prop_contexts = (
            b"persist.vendor.ovr.imu.direct_channel "
            b"u:object_r:vendor_oculus_prop:s0 exact string\n"
        )
        apply_ops(
            candidate, stage, args.toolchain, logs, "platform-permissions",
            [
                FileOp("/etc/selinux/odm_sepolicy.cil", policies["platform"], sepolicy_meta, 1794949634),
                FileOp("/etc/selinux/odm_property_contexts", prop_contexts,
                       attrs(0o100644, "sepolicy_file"), 1794949634),
                FileOp("/etc/selinux/odm_hwservice_contexts", hw_platform,
                       attrs(0o100644, "vendor_configs_file"), 1794949634),
            ],
            Volume, 1794949634,
            pre_removes=["/etc/selinux/odm_sepolicy.cil", "/etc/selinux/odm_hwservice_contexts"],
        )
        report["stages"].append({"name": "platform-permissions", "epoch": 1794949634})

        # Native display / Composer components and build.prop refresh.
        ops = []
        with args.quest_odm.open("rb") as stream:
            donor = Volume(stream, offset=0)
            hm = "vendor.oculus.hardware.graphics.composer"
            manifest_path = f"/etc/vintf/manifest/{hm}@1.1-impl-seacliff.xml"
            hal_paths = [
                f"/lib/{hm}@1.0.so", f"/lib/{hm}@1.1.so", f"/lib/hw/{hm}@1.1-impl-seacliff.so",
                f"/lib64/{hm}@1.0.so", f"/lib64/{hm}@1.1.so", f"/lib64/hw/{hm}@1.1-impl-seacliff.so",
                manifest_path,
            ]
            known_dirs = {"/", "/etc", "/etc/vintf", "/lib64"}
            for index, path in enumerate(hal_paths):
                parent = path.rsplit("/", 1)[0] or "/"
                if path == manifest_path:
                    parent = "/etc/vintf/manifest"
                if parent not in known_dirs:
                    meta = metadata(donor.inode_at(parent))
                    ops.append(DirOp(parent, meta, 1794971517))
                    known_dirs.add(parent)
                data = donor.inode_at(path).open().read()
                ops.append(FileOp(path, data, metadata(donor.inode_at(path)), 1794971517))
            composer_dir_meta = {p.path for p in ops if isinstance(p, DirOp)}
            require(known_dirs == {"/", "/etc", "/etc/vintf", "/lib64", "/lib", "/lib/hw", "/lib64/hw", "/etc/vintf/manifest"},
                    "Unexpected composer directory set")
        with candidate.open("rb") as stream:
            current_prop = Volume(stream, offset=0).inode_at("/etc/build.prop").open().read()
        require(sha_bytes(current_prop) == BUILD_PROP_SHA["stock"], "Original ODM build.prop differs")
        prop_native = current_prop.rstrip() + (
            b"\n# VRX native display rate, verified through original Meta IComposer\n"
            b"debug.oculus.refreshRate=90\n"
        )
        require(sha_bytes(prop_native) == BUILD_PROP_SHA["native_refresh"], "Native refresh build.prop differs")
        ops.append(FileOp("/etc/build.prop", prop_native, attrs(0o100600, "vendor_configs_file"), 1794971517))
        rules = [
            rb"/odm/lib(64)?/vendor\.oculus\.hardware\.graphics\.composer@1\.[01]\.so u:object_r:same_process_hal_file:s0",
            rb"/odm/lib(64)?/hw/vendor\.oculus\.hardware\.graphics\.composer@1\.1-impl-seacliff\.so u:object_r:same_process_hal_file:s0",
            rb"/odm/etc/vintf/manifest(/.*)? u:object_r:vendor_configs_file:s0",
            rb"/odm/etc/build\.prop u:object_r:vendor_configs_file:s0",
        ]
        contexts_refresh = contexts_qvr.rstrip() + b"\n\n" + b"\n".join(rules) + b"\n"
        require(sha_bytes(contexts_refresh) == CONTEXT_SHA["native_refresh"], "Native refresh contexts differ")
        ops.append(FileOp("/etc/selinux/odm_file_contexts", contexts_refresh, contexts_meta, 1794971517))
        apply_ops(candidate, stage, args.toolchain, logs, "native-refresh", ops, Volume, 1794971517)
        report["stages"].append({"name": "native-refresh", "epoch": 1794971517})

        # Hexagon host library and runtime log rc.
        libhexagon, _ = read_image_member(args.quest_vendor, "/lib64/libhexagon.so", Volume)
        contexts_hex = contexts_refresh.rstrip() + b"\n/odm/lib64/libhexagon\\.so u:object_r:same_process_hal_file:s0\n"
        require(sha_bytes(contexts_hex) == CONTEXT_SHA["hexagon_client"], "Hexagon contexts differ")
        runtime_log_rc = (
            b"on post-fs-data\n"
            b"    setprop log.tag.MRSS VERBOSE\n"
            b"    setprop log.tag.TrackingService VERBOSE\n"
            b"    setprop log.tag.SensorService VERBOSE\n"
            b"    setprop log.tag.VrSensors-HidlWrapper VERBOSE\n"
        )
        apply_ops(
            candidate, stage, args.toolchain, logs, "hexagon-client",
            [
                FileOp("/lib64/libhexagon.so", libhexagon, attrs(0o100644, "same_process_hal_file"), 1794990588),
                FileOp("/etc/selinux/odm_file_contexts", contexts_hex, contexts_meta, 1794990588),
                FileOp("/etc/init/vrx-meta-runtime-log.rc", runtime_log_rc, config_meta, 1794990588),
            ],
            Volume, 1794990588,
        )

        # DSP user-space libraries (Quest vendor originals).
        ops = [
            DirOp("/lib/rfsa", attrs(0o040755, "vendor_file"), 1794991588),
            DirOp("/lib/rfsa/adsp", attrs(0o040755, "vendor_file"), 1794991588),
        ]
        contexts_dsp = contexts_hex.rstrip() + b"\n/odm/lib/rfsa/adsp(/.*)? u:object_r:vendor_file:s0\n"
        require(sha_bytes(contexts_dsp) == CONTEXT_SHA["hexagon_dsp"], "DSP contexts differ")
        ops.append(FileOp("/etc/selinux/odm_file_contexts", contexts_dsp, contexts_meta, 1794991588))
        for name, source_path in (
            ("libhexagon_skel.so", "/lib/rfsa/adsp/libhexagon_skel.so"),
            ("libc++.so.1", "/dsp/cdsp/libc++.so.1"),
            ("libc++abi.so.1", "/dsp/cdsp/libc++abi.so.1"),
        ):
            data, _ = read_image_member(args.quest_vendor, source_path, Volume)
            ops.append(FileOp(f"/lib/rfsa/adsp/{name}", data, attrs(0o100644, "vendor_file"), 1794991588))
        apply_ops(candidate, stage, args.toolchain, logs, "hexagon-dsp-data", ops, Volume, 1794991588)
        ops = []
        for path in ("/lib/rfsa/adsp/libdfs_skel.so", "/lib/rfsa/adsp/libboltCvp_skel.so"):
            data, _ = read_image_member(args.quest_vendor, path, Volume)
            ops.append(FileOp(path, data, attrs(0o100644, "vendor_file"), 1794994171))
        apply_ops(candidate, stage, args.toolchain, logs, "meta-dsp-modules", ops, Volume, 1794994171)
        report["stages"] += [
            {"name": "hexagon-client", "epoch": 1794990588},
            {"name": "hexagon-dsp-data", "epoch": 1794991588},
            {"name": "meta-dsp-modules", "epoch": 1794994171},
        ]

        # SSC temperature service: first version, then the final AIDL build.
        contexts_ssc = contexts_dsp.rstrip() + (
            b"\n/odm/bin/vrx-ssc-imu-temperature u:object_r:vrx_ssc_imu_temperature_exec:s0\n"
            b"/dev/socket/vrx_imu_temperature u:object_r:vrx_ssc_imu_temperature_socket:s0\n"
        )
        require(sha_bytes(contexts_ssc) == CONTEXT_SHA["ssc"], "SSC contexts differ")
        ssc_init_meta = attrs(0o100644, "vendor_file")
        apply_ops(
            candidate, stage, args.toolchain, logs, "ssc-temperature-v139",
            [
                FileOp("/bin/vrx-ssc-imu-temperature", carrier(50_832),
                       attrs(0o100755, "vrx_ssc_imu_temperature_exec"), 1795046030),
                FileOp("/etc/init/vrx-ssc-imu-temperature.rc", carrier(313), ssc_init_meta, 1795046030),
                FileOp("/etc/selinux/odm_file_contexts", contexts_ssc, contexts_meta, 1795046030),
                FileOp("/etc/selinux/odm_sepolicy.cil", policies["ssc"], sepolicy_meta, 1795046030),
            ],
            Volume, 1795046030,
        )

        # Head lifecycle final QVR pose binary and policy.
        apply_ops(
            candidate, stage, args.toolchain, logs, "head-lifecycle-v153",
            [
                FileOp("/bin/vrx-qvr-pose-probe", component_paths["qvr"].read_bytes(), pose_meta, 1795059413),
                FileOp("/etc/selinux/odm_sepolicy.cil", policies["interactive"], sepolicy_meta, 1795059413),
            ],
            Volume, 1795059413,
        )

        ssc_rc_final = (
            "service vrx-ssc-imu-temperature /odm/bin/vrx-ssc-imu-temperature\n"
            "    interface aidl vrx.hardware.imutemperature.IImuTemperature/default\n"
            "    class late_start\n"
            "    user system\n"
            "    group system\n"
            "    socket vrx_imu_temperature seqpacket 0660 system system u:r:vrx_ssc_imu_temperature:s0\n"
            "    disabled\n"
            "    restart_period 15\n\n"
            "on property:sys.boot_completed=1\n"
            "    start vrx-ssc-imu-temperature\n"
        ).encode("ascii")
        imu_vintf = (
            '<manifest version="2.0" type="device">\n'
            '    <hal format="aidl">\n'
            '        <name>vrx.hardware.imutemperature</name>\n'
            '        <version>1</version>\n'
            '        <fqname>IImuTemperature/default</fqname>\n'
            '    </hal>\n'
            '</manifest>\n'
        ).encode("ascii")
        apply_ops(
            candidate, stage, args.toolchain, logs, "ssc-temperature-v181",
            [
                FileOp("/bin/vrx-ssc-imu-temperature", component_paths["ssc"].read_bytes(),
                       attrs(0o100755, "vrx_ssc_imu_temperature_exec"), 1795095581),
                FileOp("/etc/init/vrx-ssc-imu-temperature.rc", ssc_rc_final, ssc_init_meta, 1795095581),
                FileOp("/etc/selinux/odm_sepolicy.cil", policies["ssc_binder"], sepolicy_meta, 1795095581),
                FileOp("/etc/vintf/manifest/vrx-imu-temperature.xml", imu_vintf, config_meta, 1795095581),
            ],
            Volume, 1795095581,
        )
        report["stages"] += [
            {"name": "ssc-temperature-v139", "epoch": 1795046030},
            {"name": "head-lifecycle-v153", "epoch": 1795059413},
            {"name": "ssc-temperature-v181", "epoch": 1795095581},
        ]

        # Tracking owner + controller session.
        apply_ops(
            candidate, stage, args.toolchain, logs, "tracking-owner-v241",
            [FileOp("/etc/init/vrx-qvr-pose-probe.rc", carrier(404), config_meta, 1797135742)],
            Volume, 1797135742,
        )
        contexts_session = contexts_ssc.rstrip() + (
            b"\n/odm/bin/vrx-controller-session u:object_r:vrx_qvr_pose_probe_exec:s0\n"
        )
        require(sha_bytes(contexts_session) == CONTEXT_SHA["session"], "Session contexts differ")
        apply_ops(
            candidate, stage, args.toolchain, logs, "session-v277",
            [
                FileOp("/etc/init/vrx-qvr-pose-probe.rc", carrier(808), config_meta, 1797160530),
                FileOp("/bin/vrx-controller-session", component_paths["session"].read_bytes(), pose_meta, 1797160530),
                FileOp("/etc/selinux/odm_file_contexts", contexts_session, contexts_meta, 1797160530),
            ],
            Volume, 1797160530,
        )
        pose_rc_final = (
            "service vrx-qvr-head-bridge /odm/bin/vrx-qvr-pose-probe --serve-head\n"
            "    class late_start\n"
            "    user system\n"
            "    group system\n"
            "    disabled\n"
            "    restart_period 5\n\n"
            "service vrx-qvr-camera-verify /odm/bin/vrx-qvr-pose-probe --verify-camera-pair\n"
            "    class late_start\n"
            "    user system\n"
            "    group system\n"
            "    disabled\n"
            "    oneshot\n"
            "    timeout_period 12\n\n"
            "on property:sys.boot_completed=1\n"
            "    start vrx-qvr-camera-verify\n\n"
            "service vrx-controller-session /odm/bin/vrx-controller-session\n"
            "    class late_start\n"
            "    user system\n"
            "    group system\n"
            "    disabled\n"
            "    oneshot\n"
            "    timeout_period 40\n\n"
            "on property:sys.boot_completed=1 && property:debug.vrx.ctrl_session=1\n"
            "    start vrx-controller-session\n"
        ).encode("ascii")
        require(len(pose_rc_final) == 673, "Final pose RC length differs")
        apply_ops(
            candidate, stage, args.toolchain, logs, "session-v278",
            [FileOp("/etc/init/vrx-qvr-pose-probe.rc", pose_rc_final, config_meta, 1797160882)],
            Volume, 1797160882,
        )
        report["stages"] += [
            {"name": "tracking-owner-v241", "epoch": 1797135742},
            {"name": "session-v277", "epoch": 1797160530},
            {"name": "session-v278", "epoch": 1797160882},
        ]

        # V287: density property, then final exact APEX.
        prop_optics = prop_native + (
            b"# Quest v74 logical UI density, independent of scanout pixels\n"
            b"ro.sf.lcd_density=200\n"
        )
        require(sha_bytes(prop_optics) == BUILD_PROP_SHA["optics"], "V287 build.prop differs")
        apply_ops(
            candidate, stage, args.toolchain, logs, "optics-v287",
            [
                FileOp("/etc/build.prop", prop_optics, attrs(0o100600, "vendor_configs_file"), 1797168548),
                FileOp("/apex/com.meta.xr.apex", final_apex, attrs(0o100644, "vendor_apex_file"), 1797168548),
            ],
            Volume, 1797168548,
        )
        report["stages"].append({"name": "optics-v287", "epoch": 1797168548})

        # Gateway v296/v297.
        helper_rc = (
            "service vrx-controller-head-helper /odm/bin/vrx-controller-head-helper\n"
            "    class late_start\n"
            "    user system\n"
            "    group system\n"
            "    restart_period 5\n"
        ).encode("ascii")
        helper_vintf = (
            '<manifest version="1.0" type="device">\n'
            '    <hal format="hidl">\n'
            '        <name>vendor.vrx.controller</name>\n'
            '        <transport>hwbinder</transport>\n'
            '        <version>1.0</version>\n'
            '        <interface>\n'
            '            <name>IHeadProvider</name>\n'
            '            <instance>default</instance>\n'
            '        </interface>\n'
            '    </hal>\n'
            '</manifest>\n'
        ).encode("ascii")
        contexts_helper = contexts_session.rstrip() + (
            b"\n/odm/bin/vrx-controller-head-helper u:object_r:vrx_controller_head_helper_exec:s0\n"
        )
        require(sha_bytes(contexts_helper) == CONTEXT_SHA["helper"], "Helper contexts differ")
        helper_meta = attrs(0o100755, "vrx_controller_head_helper_exec")
        apply_ops(
            candidate, stage, args.toolchain, logs, "gateway-v296",
            [
                FileOp("/etc/selinux/odm_sepolicy.cil", policies["helper"], sepolicy_meta, 1797351159),
                FileOp("/etc/selinux/odm_file_contexts", contexts_helper, contexts_meta, 1797351159),
                FileOp("/bin/vrx-controller-head-helper", carrier(66_360), helper_meta, 1797351159),
                FileOp("/etc/init/vrx-controller-head-helper.rc", helper_rc, config_meta, 1797351159),
                FileOp("/etc/vintf/manifest/vrx-controller-head.xml", helper_vintf, config_meta, 1797351159),
            ],
            Volume, 1797351159,
        )
        hw_v297 = hw_platform + (
            b"vendor.vrx.controller::IHeadProvider u:object_r:vrx_controller_head_hwservice:s0\n"
        )
        apply_ops(
            candidate, stage, args.toolchain, logs, "gateway-v297",
            [
                FileOp("/etc/selinux/odm_sepolicy.cil", policies["v297"], sepolicy_meta, 1797351630),
                FileOp("/etc/selinux/odm_hwservice_contexts", hw_v297,
                       attrs(0o100644, "vendor_configs_file"), 1797351630),
            ],
            Volume, 1797351630,
        )
        report["stages"] += [
            {"name": "gateway-v296", "epoch": 1797351159},
            {"name": "gateway-v297", "epoch": 1797351630},
        ]

        for name, epoch, size in (
            ("helper-v304", 1797358059, 67_136),
            ("helper-v312", 1797429293, 69_184),
        ):
            apply_ops(
                candidate, stage, args.toolchain, logs, name,
                [FileOp("/bin/vrx-controller-head-helper", carrier(size), helper_meta, epoch)],
                Volume, epoch,
            )
            report["stages"].append({"name": name, "epoch": epoch})

        prop_v331 = set_properties(
            prop_optics,
            {"ro.charger.draw_split_screen": "1", "ro.minui.default_rotation": "ROTATION_NONE"},
            "VRX native split-eye charger layout",
        )
        require(sha_bytes(prop_v331) == BUILD_PROP_SHA["v331"], "V331 ODM build.prop differs")
        apply_ops(
            candidate, stage, args.toolchain, logs, "v331",
            [
                FileOp("/etc/build.prop", prop_v331, attrs(0o100600, "vendor_configs_file"), 1797440278),
                FileOp("/etc/init/vrx-sctrl-debug.rc", carrier(294), config_meta, 1797440278),
            ],
            Volume, 1797440278,
        )
        sctrl_final = (
            "# V332 diagnostic: libsctrl reads persist.debug_sctrlloglevel once\n"
            "# when HandShankService initializes its native context. Normal value is 8;\n"
            "# 2 enables VERBOSE/DEBUG/INFO/WARN messages. Trigger after ODM rc import.\n"
            "on boot\n"
            "    setprop persist.debug_sctrlloglevel 2\n"
            "    setprop persist.log.tag.SCTRL V\n\n"
            "on property:sys.boot_completed=1\n"
            "    setprop persist.debug_sctrlloglevel 2\n"
            "    setprop persist.log.tag.SCTRL V\n"
        ).encode("ascii")
        apply_ops(
            candidate, stage, args.toolchain, logs, "v332",
            [FileOp("/etc/init/vrx-sctrl-debug.rc", sctrl_final, config_meta, 1797442056)],
            Volume, 1797442056,
        )
        apply_ops(
            candidate, stage, args.toolchain, logs, "v334",
            [FileOp("/bin/vrx-controller-head-helper", component_paths["helper"].read_bytes(),
                    helper_meta, 1797444139)],
            Volume, 1797444139,
        )
        report["stages"] += [
            {"name": "v331", "epoch": 1797440278},
            {"name": "v332", "epoch": 1797442056},
            {"name": "v333-preserve", "epoch": 1797442056},
            {"name": "v334-helper", "epoch": 1797444139},
            {"name": "v335-v336-preserve", "epoch": 1797444139},
        ]

        # Final primary-superblock bookkeeping pins.  s_kbytes_written reflects
        # the historical cumulative write counter; equivalent intermediate
        # APEX rewrites with identical sparse layout are coalesced here.
        with candidate.open("r+b") as stream:
            stream.seek(1024 + 48)
            stream.write((1797444139).to_bytes(4, "little"))
            stream.seek(1024 + 64)
            stream.write((1794847788).to_bytes(4, "little"))
            stream.seek(1024 + 376)
            stream.write((940783).to_bytes(8, "little"))
            stream.flush()

        result = subprocess.run(
            [str(args.toolchain / "e2fsck.exe"), "-fn", str(candidate)],
            cwd=work, capture_output=True, check=False, timeout=300,
        )
        (logs / "final.e2fsck.log").write_bytes(result.stdout + result.stderr)
        require(result.returncode == 0, f"Final e2fsck failed: {result.returncode}")
        require(candidate.stat().st_size == IMAGE_BYTES, "Final ODM length differs")
        helper_data, helper_attrs = read_image_member(candidate, "/bin/vrx-controller-head-helper", Volume)
        require(helper_data == component_paths["helper"].read_bytes() and helper_attrs == helper_meta,
                "Installed head helper or metadata differs from source build")
        installed_apex, _ = read_image_member(candidate, "/apex/com.meta.xr.apex", Volume)
        require(installed_apex == final_apex, "Installed XR APEX differs from the verified build")
        actual_sha = sha_file(candidate)
        reference_equal = None
        if reference is not None:
            with candidate.open("rb") as left, reference.open("rb") as right:
                reference_equal = True
                while True:
                    a = left.read(4 * 1024 * 1024)
                    b = right.read(4 * 1024 * 1024)
                    if a != b:
                        reference_equal = False
                        break
                    if not a:
                        break
        candidate.replace(final_image)
        require(sha_file(final_image) == actual_sha, "Final copied ODM identity differs")
        report.update({
            "status": "odm_b_built",
            "matches_historical_image": actual_sha == TARGET_SHA,
            "runtime_validated": False,
            "image": final_image.name,
            "bytes": IMAGE_BYTES,
            "sha256": actual_sha,
            "e2fsck_exit": 0,
            "reference_byte_equal": reference_equal,
            "superblock_bookkeeping_pins": {
                "s_mkfs_time": 1794845363,
                "s_lastcheck": 1794847788,
                "s_wtime": 1797444139,
                "s_kbytes_written": 940783,
            },
            "layout_carriers": "Used only for overwritten intermediate members; no carrier text remains in final files.",
            "inputs": {
                "stock_odm_sha256": STOCK_ODM_SHA,
                "quest_odm_sha256": QUEST_ODM_SHA,
                "quest_vendor_sha256": QUEST_VENDOR_SHA,
                "quest_system_sha256": QUEST_SYSTEM_SHA,
                "vrx_persist_sha256": VRX_PERSIST_SHA,
                "vndk_apex_sha256": VNDK_SHA,
            },
            "remaining_gap": (
                "Closes only the 2026-12-18 B-slot ODM_B base image. "
                "No A-slot, super image, A/B flash package, device write or runtime validation is included."
            ),
        })
        exit_code = 0
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        report["originals_unchanged"] = (
            sha_file(args.source) == STOCK_ODM_SHA
            and sha_file(args.quest_odm) == QUEST_ODM_SHA
            and sha_file(args.quest_vendor) == QUEST_VENDOR_SHA
            and sha_file(args.quest_system) == QUEST_SYSTEM_SHA
            and sha_file(args.vrx_persist) == VRX_PERSIST_SHA
            and (reference is None or sha_file(reference) == TARGET_SHA)
        )
        if not report["originals_unchanged"]:
            report["status"] = "input_integrity_failure"
            exit_code = 1
        (output / "result.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(json.dumps(report, indent=2, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
