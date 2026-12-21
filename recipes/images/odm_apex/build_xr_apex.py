"""Deterministically rebuild the final ODM Quest XR APEX from locked inputs.

Only source-defined runtime transformations are applied.  The build starts
from the original Quest Pro v74 ODM APEX, replays the reviewed payload edit
ladder with fixed ext4 timestamps, and signs once with the final fixed ZIP
entry times.  This recipe builds the APEX component only, not an ODM image.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[3]
SOURCE = PROJECT / "src" / "odm" / "xr_apex"

QUEST_ODM_SHA = "cdd0593c60aa8a204a27ef3d9a7cdd1baf3e68942230cd8b95d924e638661a7e"
QUEST_ODM_BYTES = 73330688
QUEST_APEX_SHA = "ea82574d4cfc4cf1c50c941f6ea5ec06a59c115e32f23c24e7fc5595fa667056"
QUEST_APEX_BYTES = 52358837
VRX_PERSIST_SHA = "163d60cc37470d5d2a8969fd17f8e7a06a0fb9c74b48863a9e3f42d87ee49c5b"
VRX_PERSIST_BYTES = 33554432
OPTICS_SERVER_SHA = "e692edca0200808e56d1a3616fe0b2fc08809385ab0074a87422dee38560739f"
FINAL_APEX_BYTES = 72380744
V10_RUNTIME_SHA = "b42b275c5a4ec559e93bcaf86aeeca6c20d99f4a881b1ff9f80cb042bc006b56"
V10_HASH_SEED = "29cc1bb1-9daa-4403-87be-cd180fcecbbd"
ORIGINAL_RUNTIME_SHA = "a1f723999c880b1a97f568e4a3687c1b1cfc7cd997506bb8a6f81fd2a8fec882"
MESH_V016_SHA = "bafee38fd91df40519917fb50ca0018c728ebd727ec0d6ac117fc45accc6793b"
MESH_FINAL_SHA = "4ed74d2f5822533afb4beb951547916863ed4bb619b9f7a459c2b8a0be2780ac"
EXT4_PY_SHA = "a416e4d414aaef75214b3c977692275ec0b9351b0a59edcdd90237cfbc52275a"
CRC_EXTENSION_SHA = "15bcc02b5bbab49ec983cef4ccc7d9f42ef1f111935943a8e2b392ed1f8a7e13"
AVB_TOOL_SHA = "b86c78cdb3b8b873d7bae9f82047dcd926ea934f490bf66f08e1085b647de9c9"

STAGE_BODY_SHA = {
    "v10": "8346f1862595b2a22e100f1f9e38c45429c66d6ccde1cb5ed97ca4d278a6d6e6",
    "perf": "2b638e277eb92c03aabfae192c887b2ac6a441989f66a92ae333aaa9c0ae90d5",
    "shader": "703f448a0fd28b1b45031e3c9722e670d76d81184df49e8583aa99ec61be0606",
    "scene": "c4394720a1d30d8b5a722692ad0151a422ca1e675f8630212971d62c8010f80b",
}
STAGE_ORDER = (*STAGE_BODY_SHA, "ctrl", "faceeye", "mesh", "frame", "aperture", "stage",
               "sampled", "native", "projection", "factory", "optics")
STAGE_EPOCH = {
    "v10_mkfs": 1794847780,
    "v10_restore": 1794847781,
    "v10_install": 1794847782,
    "perf": 1794851758,
    "shader": 1794852563,
    "scene": 1794858597,
    "ctrl": 1794858854,
    "faceeye": 1794879330,
    "mesh": 1794880114,
    "frame": 1794881791,
    "aperture": 1794882523,
    "stage": 1794884203,
    "sampled": 1794887341,
    "native": 1794928524,
    "projection": 1795049364,
    "factory": 1795057096,
    "optics": 1797168531,
}

EXT4_TOOLS = {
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
RUNTIME_KEYS = {
    "avb.pem": "292ce2fdc8cbeefb1f3b138c7c754ae73192086acf8d7c6dec1222afdf17be15",
    "container.pk8": "c0b22de4765f793c93fce18c5475fef891b2ff64bb3917a766d1dcb53e41ede0",
    "container.x509.pem": "221ee7de12fd99a6fe531d8e5c75e8190a82be7946fd779650e98a26393e0e68",
}
NDK_TOOLS = {
    "clang.exe": "d5962dc3301294b177963416c23f1987c5ddb2c3e88ce0a5bddb6bd98961e4ef",
    "ld.lld.exe": "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
    "llvm-objcopy.exe": "c9db9b713e97bfa59d8bf54d4282cac7abd9aa3722d77f02547ad20e607256cc",
}
SDK_TOOLS = {
    "build-tools/35.0.0/zipalign.exe": "aa2475ce201962b871fb8daec020da03fd6292c9c1f422cd0fe2e39b20d4f673",
    "build-tools/35.0.0/libwinpthread-1.dll": "c8544462f6129139a4ccd1739afdaf8e93e73c9602b4a5f2610a30ecbc08f36b",
    "build-tools/35.0.0/lib/apksigner.jar": "00ef9948f843fe395d2440ae3ef41405b8040a6d5d46493bd1902ac0ee6deae7",
    "jdk17tmp/jdk-17.0.20.1+1/bin/java.exe": "6db7759259dc79800c5c6014f0ec68961a1fe69c36bb9b2a15a42c3b0c413f6a",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ext4_fingerprint(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*.py")):
        if "__pycache__" not in path.parts:
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verified_output(directory: Path) -> Path:
    allowed = PROJECT / "out" / "odm_apex"
    candidate = directory.absolute()
    require(candidate != allowed and allowed in candidate.parents, "Output must be a fresh child of out/odm_apex")
    for item in [candidate, *candidate.parents]:
        if item == PROJECT.parent:
            break
        if item.exists():
            require(not item.is_symlink(), f"Symlink output component is forbidden: {item}")
            attrs = getattr(item.stat(), "st_file_attributes", 0)
            require(not attrs & 0x400, f"Reparse-point output component is forbidden: {item}")
    require(not candidate.exists(), f"Refusing to overwrite an existing output: {candidate}")
    require(allowed.resolve() in candidate.resolve().parents, "Resolved output escaped out/odm_apex")
    return candidate


def epoch_token(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y%m%d%H%M%S")


def run_tool(
    arguments: list[str],
    logfile: Path,
    cwd: Path,
    extra_env: dict[str, str] | None = None,
    timeout: int = 900,
    allowed: tuple[int, ...] = (0,),
) -> int:
    environment = {**os.environ, "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1"}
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
    require(result.returncode in allowed, f"Command failed ({result.returncode}): {arguments[0]}")
    return result.returncode


def verify_pins(
    quest_odm: Path,
    persist: Path,
    runtime_keys: Path,
    toolchain: Path,
    ext4_module: Path,
    sdk_root: Path,
) -> None:
    for path, size, expected, label in (
        (quest_odm, QUEST_ODM_BYTES, QUEST_ODM_SHA, "Quest ODM"),
        (persist, VRX_PERSIST_BYTES, VRX_PERSIST_SHA, "VRX persist"),
    ):
        require(path.is_file(), f"Missing input: {path}")
        require(path.stat().st_size == size, f"Unexpected {label} length")
        require(sha256(path) == expected, f"{label} SHA256 mismatch")
    for name, expected in RUNTIME_KEYS.items():
        require(sha256(runtime_keys / name) == expected, f"Runtime key mismatch: {name}")
    for name, expected in EXT4_TOOLS.items():
        require(sha256(toolchain / name) == expected, f"ext4 tool mismatch: {name}")
    require(sha256(SOURCE / "avbtool_android_12l.py") == AVB_TOOL_SHA, "avbtool source mismatch")
    for relative, expected in SDK_TOOLS.items():
        require(sha256(sdk_root / relative) == expected, f"SDK tool mismatch: {relative}")
    ndk = sdk_root / "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
    for name, expected in NDK_TOOLS.items():
        require(sha256(ndk / name) == expected, f"NDK tool mismatch: {name}")
    require(ext4_fingerprint(ext4_module) == EXT4_PY_SHA, "Python ext4 reader fingerprint mismatch")
    require(
        sha256(ext4_module / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_EXTENSION_SHA,
        "CRC extension fingerprint mismatch",
    )


def load_modules(sdk_root: Path):
    os.environ["VRX_ANDROID_SDK"] = str(sdk_root)
    sys.path[:0] = [str(SOURCE), str(PROJECT / "src/system_ext/config"),
                    str(PROJECT / "toolchain" / "local" / "python-ext4")]
    import audit_boot
    import build_boot_probe
    import build_vrx_frame_trace
    import build_vrx_guardian_runtime
    import build_vrx_performance_profile
    import build_vrx_quest_mesh
    import build_xr_odm_probe
    import build_xr_runtime_rom
    import ext4
    import vrx_compositor_timing
    import vrx_subsampled_shader

    build_xr_runtime_rom.SDK = sdk_root
    build_xr_runtime_rom.BUILD_TOOLS = sdk_root / "build-tools" / "35.0.0"
    build_xr_runtime_rom.JAVA = sdk_root / "jdk17tmp/jdk-17.0.20.1+1/bin/java.exe"
    build_xr_runtime_rom.TOOLS = PROJECT / "toolchain" / "local" / "ext4"
    build_xr_runtime_rom.AVB_TOOL = SOURCE / "avbtool_android_12l.py"
    ndk = sdk_root / "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
    build_vrx_performance_profile.NDK = ndk
    build_vrx_frame_trace.NDK = ndk
    build_vrx_quest_mesh.NDK = ndk
    build_vrx_guardian_runtime.NDK = ndk
    return {
        "audit": audit_boot,
        "boot": build_boot_probe,
        "frame": build_vrx_frame_trace,
        "guardian": build_vrx_guardian_runtime,
        "performance": build_vrx_performance_profile,
        "mesh": build_vrx_quest_mesh,
        "odm": build_xr_odm_probe,
        "runtime": build_xr_runtime_rom,
        "ext4": ext4,
        "shader": vrx_subsampled_shader,
        "timing": vrx_compositor_timing,
    }


def write_commands(work: Path, name: str, epoch: int, commands: list[str]) -> Path:
    path = work / name
    path.write_text(f"set_current_time {epoch_token(epoch)}\n" + "\n".join(commands) + "\n", encoding="ascii")
    return path


def run_debugfs(payload: Path, work: Path, toolchain: Path, name: str, epoch: int, commands: list[str]) -> None:
    script = write_commands(work, name, epoch, commands)
    run_tool(
        [str(toolchain / "debugfs.exe"), "-w", "-f", script.name, payload.name],
        work / f"{name}.debugfs.log",
        work,
        extra_env={"E2FSPROGS_FAKE_TIME": str(epoch)},
    )
    run_tool(
        [str(toolchain / "e2fsck.exe"), "-fn", payload.name],
        work / f"{name}.fsck.log",
        work,
        extra_env={"E2FSPROGS_FAKE_TIME": str(epoch)},
    )


def install_replacements(
    payload: Path,
    work: Path,
    modules: dict[str, Any],
    replacements: dict[str, tuple[bytes, tuple | None, str | None]],
    name: str,
    epoch: int,
    toolchain: Path,
) -> None:
    """Apply ordered replacements like build_vrx_guardian_runtime.write_files."""
    Volume = modules["ext4"].Volume
    boot = modules["boot"]
    with payload.open("rb") as stream:
        volume = Volume(stream)
        expected = modules["odm"]._tree(volume)
        attributes = {}
        for path, (_, explicit_attrs, source_path) in replacements.items():
            if explicit_attrs is not None:
                attributes[path] = explicit_attrs
            else:
                require(source_path is not None, f"Missing attribute source for {path}")
                kind, attrs, *_ = expected[source_path]
                require(kind == "file", f"Attribute source is not a file: {source_path}")
                attributes[path] = attrs
    commands: list[str] = []
    for path, (data, _, _) in replacements.items():
        if path in expected:
            commands.append(f"rm {path}")
        local = work / Path(path).name
        local.write_bytes(data)
        boot.install_commands(commands, local, path, attributes[path])
    run_debugfs(payload, work, toolchain, name, epoch, commands)


def body_sha(path: Path) -> str:
    return sha256(path)


def forward_mesh_from_persist(
    persist: Path,
    display: Any,
    modules: dict[str, Any],
) -> tuple[bytes, tuple[tuple[float, float], tuple[float, float]]]:
    """The V016/V142/V151 mesh rule: direct unprojection without panel lookup."""
    audit = modules["audit"]
    mesh_mod = modules["mesh"]
    with persist.open("rb") as stream:
        volume = audit.Volume(stream)
        config = json.loads(audit.file_bytes(volume, "/slam/xr_device_config.json"))
        left_fov = audit.vrx_render_tangents(config, "left")
        right_fov = audit.vrx_render_tangents(config, "right")
        _, left = audit.normalize_vrx_lens_grid(
            audit.file_bytes(volume, "/slam/svrapi_lens_left.csv"),
            "left lens",
        )
        _, right = audit.normalize_vrx_lens_grid(
            audit.file_bytes(volume, "/slam/svrapi_lens_right.csv"),
            "right lens",
        )
    eyes = (
        audit.unproject_vrx_lens_samples(left, left_fov),
        audit.unproject_vrx_lens_samples(right, right_fov),
    )
    left_x, left_y = config["display"]["meshOffsetLeft"]
    right_x, right_y = config["display"]["meshOffsetRight"]
    mesh = mesh_mod.encode_quest_mesh(eyes, (left_fov, right_fov), display)
    return mesh, ((left_x, left_y), (right_x, right_y))


def factory_eye_texture_mesh_v151(
    mesh: bytes,
    persist: Path,
    modules: dict[str, Any],
) -> bytes:
    """V151 header-only eye texture update after validating the forward mesh."""
    audit = modules["audit"]
    mesh_mod = modules["mesh"]
    fields = list(mesh_mod.HEADER.unpack_from(mesh))
    display = mesh_mod.MeshDisplay(
        fields[2],
        fields[3],
        (fields[10], fields[11]),
        (fields[12], fields[13]),
        (fields[8], fields[9]),
        fields[6],
        fields[7],
    )
    expected, _ = forward_mesh_from_persist(persist, display, modules)
    require(mesh == expected, "V151 input mesh does not match forward persist rule")
    with persist.open("rb") as stream:
        config = json.loads(audit.file_bytes(audit.Volume(stream), "/slam/xr_device_config.json"))
    mode = config["display"]
    width, height = mode["resolution"]
    require(
        not mode.get("displayModes")
        and type(width) is int
        and type(height) is int
        and 0 < width // 2 < 65536
        and width % 2 == 0
        and 0 < height < 65536,
        "Expected one Lenovo QXR side-by-side render mode",
    )
    fields[12:14] = width // 2, height
    return mesh_mod.HEADER.pack(*fields) + mesh[mesh_mod.HEADER.size:]


def set_superblock_u32(path: Path, relative_offset: int, value: int) -> None:
    with path.open("r+b") as stream:
        stream.seek(1024 + relative_offset)
        stream.write(value.to_bytes(4, "little"))


def build_v10_payload(
    quest_odm: Path,
    output: Path,
    work: Path,
    toolchain: Path,
    modules: dict[str, Any],
) -> tuple[Path, bytes, bytes, bytes]:
    Volume = modules["ext4"].Volume
    audit = modules["audit"]
    boot = modules["boot"]
    odm = modules["odm"]
    runtime = modules["runtime"]
    with quest_odm.open("rb") as stream:
        quest_volume = Volume(stream)
        apex_bytes = audit.file_bytes(quest_volume, runtime.APEX)
    require(len(apex_bytes) == QUEST_APEX_BYTES and sha256_bytes(apex_bytes) == QUEST_APEX_SHA,
            "Quest original XR APEX identity differs")
    with ZipFile(io.BytesIO(apex_bytes)) as module:
        payload_bytes = module.read("apex_payload.img")
    original_payload = Volume(io.BufferedReader(io.BytesIO(payload_bytes)))
    apk_bytes = audit.file_bytes(original_payload, runtime.APK)
    with ZipFile(io.BytesIO(apk_bytes)) as driver:
        original_server = driver.read("lib/arm64-v8a/libvrruntimeservice.so")
        original_client = driver.read("lib/arm64-v8a/libvrapiimpl.so")
    require(sha256_bytes(original_server) == ORIGINAL_RUNTIME_SHA, "Original VrDriver server SHA differs")
    # Original Guardian client hash is validated by adapt_scene_queries.
    adapted_runtime = runtime.adapt_runtime(original_server, True, True)
    require(sha256_bytes(adapted_runtime) == V10_RUNTIME_SHA, "V10 adapted runtime SHA differs")

    payload = work / "apex_payload.img"
    entries = odm._tree(original_payload)
    uuid = str(original_payload.uuid)
    run_tool(
        [
            str(toolchain / "mke2fs.exe"),
            "-t", "ext4", "-b", "4096", "-I", "256", "-N", "256", "-m", "0",
            "-U", uuid, "-E", f"hash_seed={V10_HASH_SEED}",
            "-O", "^has_journal,^64bit,^metadata_csum",
            payload.name, str(runtime.PAYLOAD_FS_BYTES // 4096),
        ],
        work / "v10.mke2fs.log",
        work,
        extra_env={"E2FSPROGS_FAKE_TIME": str(STAGE_EPOCH["v10_mkfs"])},
    )
    batch: list[str] = []
    for path, (kind, attrs, *_) in entries.items():
        if kind == "directory":
            if path not in ("/", "/lost+found"):
                batch.append(f"mkdir {path}")
            odm._metadata_commands(batch, work, path, attrs)
    for path, (kind, attrs, *_) in entries.items():
        if kind == "file":
            source = work / ("stock_" + path.strip("/").replace("/", "_"))
            source.write_bytes(audit.file_bytes(original_payload, path))
            boot.install_commands(batch, source, path, attrs)
        elif kind != "directory":
            raise RuntimeError(f"Unsupported original APEX payload entry: {path}")
    run_debugfs(payload, work, toolchain, "v10_restore", STAGE_EPOCH["v10_restore"], batch)

    dir_attrs = boot.metadata(original_payload.inode_at(runtime.APP))
    lib_attrs = boot.metadata(original_payload.inode_at("/lib64/libc++_shared.so"))
    batch = []
    for path in (f"{runtime.APP}/lib", f"{runtime.APP}/lib/arm64"):
        batch.append(f"mkdir {path}")
        odm._metadata_commands(batch, work, path, dir_attrs)
    native = work / runtime.LIBRARY
    native.write_bytes(adapted_runtime)
    boot.install_commands(batch, native, runtime.ROM_LIBRARY, lib_attrs)
    run_debugfs(payload, work, toolchain, "v10_install", STAGE_EPOCH["v10_install"], batch)
    require(body_sha(payload) == STAGE_BODY_SHA["v10"], "V10 payload body identity differs")
    return payload, apex_bytes, original_server, original_client


def deterministic_sign_apex(
    original_apex: bytes,
    payload_body: Path,
    sign_dir: Path,
    runtime_keys: Path,
    runtime_module: Any,
) -> Path:
    import zipfile

    payload_bytes = payload_body.stat().st_size
    if payload_bytes == 64 * 1024 * 1024:
        partition_size = payload_bytes + 1024 * 1024
    elif payload_bytes == 71303168:
        partition_size = payload_bytes + 1024 * 1024
    else:
        raise RuntimeError(f"Unexpected APEX payload body length: {payload_bytes}")
    sign_dir.mkdir(exist_ok=False)
    payload = sign_dir / "apex_payload.img"
    shutil.copyfile(payload_body, payload)
    payload_time = (2026, 12, 13, 21, 28, 54)
    other_time = (2026, 12, 13, 21, 28, 56)

    class FixedZipTime:
        time = staticmethod(time.time)

        def localtime(self, secs=None):
            return time.struct_time((*other_time, 0, 0, -1))

    old_zip_time = zipfile.time
    old_from_file = zipfile.ZipInfo.from_file

    def from_file(cls, filename, arcname=None, *, strict_timestamps=True):
        info = old_from_file.__func__(cls, filename, arcname, strict_timestamps=strict_timestamps)
        if Path(filename).name == "apex_payload.img":
            info.date_time = payload_time
        return info

    zipfile.time = FixedZipTime()
    zipfile.ZipInfo.from_file = classmethod(from_file)
    try:
        signed = runtime_module.sign_apex(
            original_apex,
            payload,
            sign_dir,
            runtime_keys,
            partition_size=partition_size,
        )
    finally:
        zipfile.time = old_zip_time
        zipfile.ZipInfo.from_file = old_from_file
    return signed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "quest-odm",
        "vrx-dtbo-a",
        "vrx-dtbo-b",
        "vrx-persist",
        "runtime-keys",
        "toolchain",
        "ext4-module",
        "sdk-root",
        "output",
    ):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--through", choices=STAGE_ORDER, default="optics")
    parser.add_argument(
        "--layout-apexes",
        action="store_true",
        help=(
            "Also sign the five layout-distinct payload prefixes (v10, perf, "
            "scene, mesh, frame) under work/layout_apexes for full ODM_B assembly"
        ),
    )
    args = parser.parse_args()
    sys.path.insert(0, str(PROJECT))
    from src.odm.display.extract_panel_config import load_panel, PINS
    panel = load_panel(args.vrx_dtbo_a, args.vrx_dtbo_b)
    quest_odm = args.quest_odm.resolve()
    persist = args.vrx_persist.resolve()
    runtime_keys = args.runtime_keys.resolve()
    toolchain = args.toolchain.resolve()
    ext4_module = args.ext4_module.resolve()
    sdk_root = args.sdk_root.resolve()
    output = verified_output(args.output)
    verify_pins(quest_odm, persist, runtime_keys, toolchain, ext4_module, sdk_root)
    modules = load_modules(sdk_root)
    output.mkdir(parents=True)
    work = output / "work"
    work.mkdir()
    layout_apex_dir = work / "layout_apexes"
    layout_stages = {"v10", "perf", "scene", "mesh", "frame"}
    report: dict[str, Any] = {
        "status": "running",
        "scope": "Deterministic Quest XR APEX component only; not full ODM_B",
        "through": args.through,
        "deployable": False,
        "runtime_validated": False,
        "input_quest_odm_sha256": QUEST_ODM_SHA,
        "input_persist_sha256": VRX_PERSIST_SHA,
        "stages": [],
    }

    def emit_layout_apex(stage: str, payload_path: Path) -> None:
        if not args.layout_apexes or stage not in layout_stages:
            return
        layout_apex_dir.mkdir(parents=True, exist_ok=True)
        signed = deterministic_sign_apex(
            original_apex,
            payload_path,
            layout_apex_dir / stage,
            runtime_keys,
            modules["runtime"],
        )
        report.setdefault("layout_apexes", {})[stage] = {
            "sha256": sha256(signed),
            "bytes": signed.stat().st_size,
        }

    exit_code = 1
    try:
        payload, original_apex, original_server, original_client = build_v10_payload(
            quest_odm, output, work, toolchain, modules
        )
        report["stages"].append({"stage": "v10", "body_sha256": body_sha(payload)})
        emit_layout_apex("v10", payload)
        if args.through == "v10":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        std_attrs = lambda path: modules["boot"].metadata(
            modules["ext4"].Volume(payload.open("rb")).inode_at(path)
        )

        def read_payload_file(path: str) -> bytes:
            Volume = modules["ext4"].Volume
            with payload.open("rb") as stream:
                return modules["audit"].file_bytes(Volume(stream), path)

        def replace_files(stage: str, replacements: dict[str, tuple[bytes, tuple | None, str | None]]) -> None:
            install_replacements(payload, work, modules, replacements, stage, STAGE_EPOCH[stage], toolchain)
            digest = body_sha(payload)
            if stage in STAGE_BODY_SHA:
                require(digest == STAGE_BODY_SHA[stage], f"{stage} payload body identity differs")
            # From controller registration onwards the payload includes current
            # VRX code. Check the installed bytes against this build's inputs.
            for path, (data, attributes, _) in replacements.items():
                require(read_payload_file(path) == data, f"{stage} content mismatch for {path}")
                if attributes is not None:
                    require(existing_attrs(path) == attributes, f"{stage} metadata mismatch for {path}")
            report["stages"].append({"stage": stage, "body_sha256": digest})
            emit_layout_apex(stage, payload)

        def existing_attrs(path: str) -> tuple:
            attrs = std_attrs(path)
            return attrs

        # performance profile
        adapted, address = modules["performance"].adapt_performance(original_server, work)
        require(address == 0xA12270, "Unexpected performance entry address")
        replace_files("perf", {
            modules["runtime"].ROM_LIBRARY: (adapted, existing_attrs(modules["runtime"].ROM_LIBRARY), None),
        })
        if args.through == "perf":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # subsampled shader
        server = read_payload_file(modules["runtime"].ROM_LIBRARY)
        server, shader_info = modules["shader"].adapt_subsampled_shader(server)
        replace_files("shader", {
            modules["runtime"].ROM_LIBRARY: (server, existing_attrs(modules["runtime"].ROM_LIBRARY), None),
        })
        if args.through == "shader":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # scene queries: grow filesystem from 64 MiB to 68 MiB
        run_tool(
            [str(toolchain / "e2fsck.exe"), "-fy", "-E", "unshare_blocks", payload.name],
            work / "scene.e2fsck-grow.log",
            work,
            extra_env={"E2FSPROGS_FAKE_TIME": str(STAGE_EPOCH["scene"])},
            allowed=(0, 1),
        )
        with payload.open("r+b") as stream:
            stream.truncate(71303168)
        run_tool(
            [str(toolchain / "resize2fs.exe"), payload.name],
            work / "scene.resize2fs.log",
            work,
            extra_env={"E2FSPROGS_FAKE_TIME": str(STAGE_EPOCH["scene"])},
        )
        # e2fsck's unshare_blocks pass stamps s_lastcheck with host time even
        # under E2FSPROGS_FAKE_TIME.  The historical scene stage recorded the
        # same 2026-11-16T19:49:57Z epoch as all subsequent payload writes.
        set_superblock_u32(payload, 64, STAGE_EPOCH["scene"])
        server = read_payload_file(modules["runtime"].ROM_LIBRARY)
        server = modules["guardian"].use_external_client(server)
        client = modules["guardian"].adapt_scene_queries(original_client)
        lib_attrs = existing_attrs(modules["runtime"].ROM_LIBRARY)
        replace_files("scene", {
            modules["runtime"].ROM_LIBRARY: (server, lib_attrs, None),
            modules["guardian"].CLIENT_PATH: (client, lib_attrs, None),
        })
        if args.through == "scene":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # VRX uses the JEDI ring resource before CMS supplies a model ID.
        client = read_payload_file(modules["guardian"].CLIENT_PATH)
        client = modules["guardian"].select_vrx_ring_model(client)
        replace_files("ctrl", {
            modules["guardian"].CLIENT_PATH: (client, existing_attrs(modules["guardian"].CLIENT_PATH), None),
        })
        if args.through == "ctrl":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # no face/eye hardware
        server = read_payload_file(modules["runtime"].ROM_LIBRARY)
        server = modules["guardian"].disable_face_eye_hardware(server)
        replace_files("faceeye", {
            modules["runtime"].ROM_LIBRARY: (server, existing_attrs(modules["runtime"].ROM_LIBRARY), None),
        })
        if args.through == "faceeye":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # lens mesh
        mesh_mod = modules["mesh"]
        mesh_display = mesh_mod.MeshDisplay(
            0,
            0,
            (4560, 2280),
            (1216, 1344),
            (0.07660317420959473, 0.03830158710479736),
            0.06400000303983688,
            0.0,
        )
        mesh, offsets = forward_mesh_from_persist(persist, mesh_display, modules)
        require(sha256_bytes(mesh) == MESH_V016_SHA, "V016 mesh SHA differs")
        require(offsets == ((-0.0013, 0.0004), (0.002, -0.0005)), "Unexpected mesh offsets")
        server = read_payload_file(modules["runtime"].ROM_LIBRARY)
        server = modules["guardian"].adapt_quest_mesh_positions(server, mesh, offsets, work, bundled=True)
        mesh_attrs = existing_attrs("/etc/scads_init.rc")
        replace_files("mesh", {
            mesh_mod.APEX_MESH_PATH: (mesh, mesh_attrs, None),
            modules["runtime"].ROM_LIBRARY: (server, existing_attrs(modules["runtime"].ROM_LIBRARY), None),
        })
        lens_client = read_payload_file(modules["guardian"].CLIENT_PATH)
        if args.through == "mesh":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        lens_payload = work / "lens_payload.img"
        shutil.copyfile(payload, lens_payload)

        # frame trace is an independent branch from the lens baseline
        payload = work / "frame_payload.img"
        shutil.copyfile(lens_payload, payload)
        client = modules["frame"].trace_client(lens_client, work, aperture_state=False, stage_preview=False)
        replace_files("frame", {
            modules["guardian"].CLIENT_PATH: (client, existing_attrs(modules["guardian"].CLIENT_PATH), None),
        })
        if args.through == "frame":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # aperture trace is another independent branch from the lens baseline
        payload = work / "aperture_payload.img"
        shutil.copyfile(lens_payload, payload)
        client = modules["frame"].trace_client(lens_client, work, aperture_state=True, stage_preview=False)
        replace_files("aperture", {
            modules["guardian"].CLIENT_PATH: (client, existing_attrs(modules["guardian"].CLIENT_PATH), None),
        })
        if args.through == "aperture":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # stage preview is the branch that continues into the final lineage
        payload = work / "apex_payload_final_chain.img"
        shutil.copyfile(lens_payload, payload)
        client = modules["frame"].trace_client(lens_client, work, aperture_state=True, stage_preview=True)
        replace_files("stage", {
            modules["guardian"].CLIENT_PATH: (client, existing_attrs(modules["guardian"].CLIENT_PATH), None),
        })
        if args.through == "stage":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # sampled RGB preview
        server = read_payload_file(modules["runtime"].ROM_LIBRARY)
        server, sampled_info = modules["shader"].preview_sampled_rgb(server)
        replace_files("sampled", {
            modules["runtime"].ROM_LIBRARY: (server, existing_attrs(modules["runtime"].ROM_LIBRARY), None),
        })
        if args.through == "sampled":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # native stage capability
        server = read_payload_file(modules["runtime"].ROM_LIBRARY)
        server = modules["guardian"].adapt_stage_capability(server, work)
        replace_files("native", {
            modules["runtime"].ROM_LIBRARY: (server, existing_attrs(modules["runtime"].ROM_LIBRARY), None),
        })
        if args.through == "native":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # calibrated projection defaults
        mesh = read_payload_file(mesh_mod.APEX_MESH_PATH)
        server = read_payload_file(modules["runtime"].ROM_LIBRARY)
        client = read_payload_file(modules["guardian"].CLIENT_PATH)
        server = mesh_mod.adapt_quest_default_fov(
            server,
            mesh_mod.SERVER_FOV_DEFAULT,
            mesh_mod.SERVER_OPTICAL_INIT,
            mesh,
            work,
            require_mesh=True,
        )
        client = mesh_mod.adapt_quest_default_fov(
            client,
            mesh_mod.CLIENT_FOV_DEFAULT,
            mesh_mod.CLIENT_OPTICAL_INIT,
            mesh,
            work,
        )
        replace_files("projection", {
            modules["runtime"].ROM_LIBRARY: (server, existing_attrs(modules["runtime"].ROM_LIBRARY), None),
            modules["guardian"].CLIENT_PATH: (client, existing_attrs(modules["guardian"].CLIENT_PATH), None),
        })
        if args.through == "projection":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # factory display profile
        mesh = read_payload_file(mesh_mod.APEX_MESH_PATH)
        new_mesh = factory_eye_texture_mesh_v151(mesh, persist, modules)
        server = read_payload_file(modules["runtime"].ROM_LIBRARY)
        client = read_payload_file(modules["guardian"].CLIENT_PATH)
        server = mesh_mod.adapt_vrx_display_profile(
            server,
            mesh_mod.SERVER_OPTICAL_INIT,
            mesh_mod.SERVER_FOV_DEFAULT[0],
            mesh,
            new_mesh,
        )
        client = mesh_mod.adapt_vrx_display_profile(
            client,
            mesh_mod.CLIENT_OPTICAL_INIT,
            mesh_mod.CLIENT_FOV_DEFAULT[0],
            mesh,
            new_mesh,
        )
        replace_files("factory", {
            mesh_mod.APEX_MESH_PATH: (new_mesh, existing_attrs(mesh_mod.APEX_MESH_PATH), None),
            modules["runtime"].ROM_LIBRARY: (server, existing_attrs(modules["runtime"].ROM_LIBRARY), None),
            modules["guardian"].CLIENT_PATH: (client, existing_attrs(modules["guardian"].CLIENT_PATH), None),
        })
        if args.through == "factory":
            report["status"] = "payload_ladder_prefix_verified"
            report["payload_body_sha256"] = body_sha(payload)
            exit_code = 0
            return exit_code

        # final inverse lens lookup mesh
        final_display = mesh_mod.MeshDisplay(
            0,
            0,
            (4560, 2280),
            (1520, 1520),
            (0.07660317420959473, 0.03830158710479736),
            0.06400000303983688,
            0.0,
        )
        final_mesh, final_offsets = mesh_mod.mesh_from_persist(persist, final_display)
        require(sha256_bytes(final_mesh) == MESH_FINAL_SHA, "Final inverse mesh SHA differs")
        require(final_offsets == ((-0.0013, 0.0004), (0.002, -0.0005)), "Unexpected final mesh offsets")
        replace_files("optics", {
            mesh_mod.APEX_MESH_PATH: (
                final_mesh,
                existing_attrs(mesh_mod.APEX_MESH_PATH),
                None,
            ),
        })
        # The optical baseline is reproducible. Develop new display adaptations on top.
        library = modules["runtime"].ROM_LIBRARY
        server = read_payload_file(library)
        require(sha256_bytes(server) == OPTICS_SERVER_SHA, "Unexpected VRX compositor before timing")
        metadata = existing_attrs(library)
        timed = modules["timing"].adapt(server, modules["performance"].NDK, work, panel)
        client_path = modules["guardian"].CLIENT_PATH
        client_metadata = existing_attrs(client_path)
        client, anchors = modules["guardian"].adapt_controller_frames(read_payload_file(client_path), work)
        install_replacements(payload, work, modules, {
                                 library: (timed, metadata, None),
                                 client_path: (client, client_metadata, None),
                             },
                             "compositor_timing", STAGE_EPOCH["optics"], toolchain)
        require(read_payload_file(client_path) == client and existing_attrs(client_path) == client_metadata,
                "Controller anchor installation failed")
        report["controller_frames"] = {"runtime_validated": False, "anchors": anchors, "vrx_model": "jedi",
                                       "index_pose": "legacy_touch_trigger_travel",
                                       "client_sha256": sha256_bytes(client)}
        require(read_payload_file(library) == timed and existing_attrs(library) == metadata,
                "Compositor timing installation failed")
        require(read_payload_file(mesh_mod.APEX_MESH_PATH) == final_mesh, "Installed VRX mesh changed")
        run_tool([str(toolchain / "e2fsck.exe"), "-fn", str(payload)], work / "timing.fsck.log", cwd=work)
        report["compositor_timing"] = {
            "baseline_sha256": OPTICS_SERVER_SHA, "runtime_sha256": sha256_bytes(timed),
            "mesh_sha256": MESH_FINAL_SHA, "runtime_validated": False,
            **panel.report(),
        }
        timed_body = body_sha(payload)
        report["stages"].append({"stage": "compositor_timing", "body_sha256": timed_body})

        signed = deterministic_sign_apex(
            original_apex,
            payload,
            output / "sign",
            runtime_keys,
            modules["runtime"],
        )
        final_path = output / "com.meta.xr.apex"
        shutil.copyfile(signed, final_path)
        require(final_path.stat().st_size == FINAL_APEX_BYTES, "Final APEX length differs")
        with ZipFile(final_path) as archive, archive.open("apex_payload.img") as body:
            require(sha256_bytes(body.read(payload.stat().st_size)) == timed_body,
                    "Signed APEX payload differs from verified compositor build")
        report.update({
            "status": "vrx_timed_apex_built",
            "artifact": final_path.name,
            "bytes": final_path.stat().st_size,
            "sha256": sha256(final_path),
            "payload_body_sha256": timed_body,
            "remaining_gap": "XR APEX component only; full ODM_B filesystem assembly and matching are separate.",
        })
        exit_code = 0
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        report["originals_unchanged"] = (
            sha256(args.vrx_dtbo_a) == PINS["a"] and sha256(args.vrx_dtbo_b) == PINS["b"]
            and sha256(quest_odm) == QUEST_ODM_SHA
            and sha256(persist) == VRX_PERSIST_SHA
            and all(sha256(runtime_keys / name) == digest for name, digest in RUNTIME_KEYS.items())
        )
        if not report["originals_unchanged"]:
            report["status"] = "input_integrity_failure"
            exit_code = 1
        (output / "result.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
