"""Build SYSTEM_EXT hardware services from reviewed source and original ROM inputs."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BLOBS = ROOT / "inputs"
LOCAL = ROOT / "toolchain/local/python-ext4"
CLANG = "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
# The QXR bootstrap embeds binder_auto_utils.h's __FILE__ in assertions.
SDK_DIAGNOSTIC_PREFIX = "E:/Gao_Ji/Ni_Xiang/android-sdk"
TOOLS = {
    "clang++.exe": "b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab",
    "ld.lld.exe": "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
}
EXTRA = {
    "device/vrx_1154/vrx_persist.img": "163d60cc37470d5d2a8969fd17f8e7a06a0fb9c74b48863a9e3f42d87ee49c5b",
    "dependencies/android_12l_gsi/gsi_vndk_v30.apex": "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a",
    "dependencies/toolchains/aosp_vndk31_headers_2df3781.tar.gz": "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab",
}
IMAGES = ("quest_system.img", "quest_system_ext.img", "vrx_system_b.img", "vrx_system_ext_b.img", "vrx_vendor_b.img")
HEADERS = (
    "external/libcxx/include",
    "out/soong/.intermediates/system/libhidl/transport/base/1.0/android.hidl.base@1.0_genc++_headers/gen",
    "out/soong/.intermediates/system/libhidl/transport/manager/1.0/android.hidl.manager@1.0_genc++_headers/gen",
    "system/core/libcutils/include",
    "system/core/libutils/include",
    "system/libbase/include",
    "system/libfmq/base",
    "system/libhidl/base/include",
    "system/libhidl/transport/include",
    "system/libhwbinder/include",
    "system/logging/liblog/include_vndk",
)
IAD_HEADERS = ("system/libfmq/include", "system/core/libsystem/include", "hardware/libhardware/include")
CAM_HEADERS = ("system/media/camera/include",)
# The V245 header's __FILE__ string is part of the MessageQueue diagnostic.
IAD_PREFIX = r"E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx\offline_vrx_meta_iad_v245\compile_d4r1xsdk"
OUTPUTS = {
    "etc/vrx-meta-imu.profile": "c2bd19e39587c902ba1192aac1b06d78b14ff273a7fd507da842251507705641",
    "bin/vrx-qxr-bootstrap": None,
    "bin/vrx-meta-iad-service": None,
    "bin/vrx-powerstate-hal": None,
    "bin/vrx-devicecert-unavailable": None,
    "bin/vrx-qxr-camera-check": None,
    "bin/vrx-charger": None,
    "etc/init/vrx-powerstate-hal.rc": "08ca6b621519e28b4f60312fd96f595ea7bd03d7192730b3b386ac151a28a863",
    "etc/init/vrx-meta-iad-service.rc": "677ed4fbc648cc0fa19cc0707cb0766df02433f324d1e447be2a55684386ee2f",
    "etc/init/vrx-devicecert-unavailable.rc": "1ba57fa52edcfe75ef770333fa42e5c0a4ead75d0c1534729038fda9c2752c47",
    "lib64/libcvp2.so": "c12939db0ccffdcb91740e1f552c68a519b67bfe5681275e093293aacf8b4726",
    "lib64/libcvp2_hfi.so": "76aefee3982f1066ccc44939d5984713a42c8cb2c517ce6375631f84522f9b3a",
    "lib64/libcvp_common.so": "a04abd9ffe42cb82ae455b26ef8299d65dbd816d7e5ff35412faf53617a9516c",
    "lib64/vrx_qxr/libc++_shared.so": "f1ce8bc0759504421da60393b8654cce473973615416254e68255306ec913222",
    "lib64/vrx_qxr/libqxrcamclient.so": "f35442aa8725c45e91cf455a97d1ae4dc51c120e0696a5eb44624643cb014336",
    "priv-app/xrcbservice/xrcbservice.apk": "7580157ca074df1b6dfdf8c91b25576c21f96266069a09b7ea119c0b0d63e713",
}
POWER_RC = b"""service vrx-powerstate-hal /system_ext/bin/vrx-powerstate-hal
    class main
    user system
    group system
    interface vendor.oculus.hardware.sensors_java@1.0::IPowerstate default
    oneshot

on property:init.svc.vrx-powerstate-hal=stopped
    setprop sys.vrx.head_mounted 0
"""
IAD_RC = b"""service vrx-meta-iad-service /system_ext/bin/vrx-meta-iad-service
    class hal
    user system
    group system
    interface vendor.oculus.hardware.sensors@1.0::IIad default
    oneshot
"""


def sha_file(path: Path) -> str:
    """Hash a source or image without loading it into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(4 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path: Path, pin: str) -> None:
    """Reject missing or altered build inputs."""
    if sha_file(path) != pin:
        raise ValueError(f"SHA-256 mismatch for {path.name}")


def verify_inputs(sdk: Path) -> dict[str, Path]:
    """Allow only project-locked factory images and build dependencies."""
    items = json.loads((ROOT / "manifests/local-inputs.lock.json").read_text("utf-8"))["items"]
    paths = {}
    for name in IMAGES:
        item, = [row for row in items if Path(row["path"]).name == name]
        path = ROOT / item["path"]
        if path.stat().st_size != item["bytes"] or not path.resolve().is_relative_to(BLOBS.resolve()):
            raise ValueError(f"Wrong factory input: {name}")
        verify(path, item["sha256"])
        paths[name] = path
    for name, pin in EXTRA.items():
        verify(BLOBS / name, pin)
        paths[Path(name).name] = BLOBS / name
    for name, pin in TOOLS.items():
        verify(sdk / CLANG / name, pin)
    return paths


def spacing(data: bytes) -> str:
    """Derive the V245 optical spacing from the locally bound factory config."""
    if hashlib.sha256(data).hexdigest() != "32083a4105dbd6fd5fdb29aad997da9773c0756c7405b212085b2c822344cb29":
        raise ValueError("Wrong VRX optical calibration")
    frustum = json.loads(data)["frustum"]
    left, right = (frustum[k + "FrustumPosition"] for k in ("left", "right"))
    if not (left[1:] == right[1:] == [0, 0] and left[0] == -right[0] and 0 < right[0] < 0.05):
        raise ValueError("Unexpected optical geometry")
    return f"{right[0] - left[0]:.9f}f"


def charger(data: bytes, config: bytes) -> bytes:
    """Keep both S1154 eyes upright in the panel's native raster."""
    if hashlib.sha256(data).hexdigest() != "1e1f03f24e7970c4ed16852204634e4ca105a6b3cb68c70c745ee0fbe9223ff4":
        raise ValueError("Unexpected original charger")
    # The locked panel is 4560x2280. Each lens has a centred zero ray.
    # meshOffset is in eye-local clip coordinates, while minui uses pixels
    # with Y increasing downward. Keep the eye order through the final blit.
    display = json.loads(config)["display"]
    def center(side: str) -> tuple[int, int]:
        x, y = display["meshOffset" + side]
        return round(x * 2280 / 2), round(-y * 2280 / 2)

    lx, ly = center("Left")
    rx, ry = center("Right")
    out = bytearray(data)

    def patch(pc: int, before: str, word: int) -> None:
        if data[pc:pc + 4] != bytes.fromhex(before):
            raise ValueError(f"Unexpected S1154 charger instruction at {pc:#x}")
        out[pc:pc + 4] = word.to_bytes(4, "little")

    def shift(dst: int, src: int, delta: int) -> int:
        if abs(delta) >= 1140:
            raise ValueError("Charger projection outside eye region")
        return (0x51000000 if delta < 0 else 0x11000000) | (abs(delta) << 10) | (src << 5) | dst

    # The v74 product sprite has its terminal on the right and LEDs below.
    # Rotating the whole framebuffer reverses the glyphs AND swaps the eyes.
    # Use S1154's zero-rotation path for both gr_text and gr_blit, independent
    # of Quest's product-wide ROTATION_CUSTOM property.
    upright = 0x1F538
    if (b"libiad-utils.so" in data
            or data[upright:upright + 8] != bytes.fromhex("e8031f2a12000014")
            or data[0x1F58C:0x1F590] != bytes.fromhex("48e908b9")):
        raise ValueError("Expected S1154 zero rotation and minui store")
    patch(0x13ACC, "0801090a", 0x52800028)  # split width before centring either eye
    patch(0x1F47C, "aa035c38", 0x14000000 | ((upright - 0x1F47C) // 4))
    # gr_blit: the second draw starts at the first draw's X plus one eye.
    if abs(lx) >= 1140:
        raise ValueError("Invalid left lens centre")
    patch(0x13D78, "ea1e40b9", (0x12800000 | (~lx << 5) if lx < 0 else 0x52800000 | (lx << 5)) | 10)
    patch(0x13DD8, "e603162a", shift(6, 22, ly))
    patch(0x13DFC, "1705094b", shift(23, 8, rx - lx))
    patch(0x13E30, "e603162a", shift(6, 22, ry))
    # gr_text: both calls start at the same unshifted eye-local text origin.
    patch(0x13EB4, "0101170b", shift(1, 23, lx))
    patch(0x13EAC, "e203152a", shift(2, 21, ly))
    patch(0x13ED8, "e802084b", shift(8, 23, rx))
    patch(0x13ED4, "e203152a", shift(2, 21, ry))
    return bytes(out)


def extract_headers(path: Path, work: Path) -> None:
    """Extract only standard ALLOWED header directories, excluding links."""
    prefixes = tuple(name + "/" for name in HEADERS + IAD_HEADERS + CAM_HEADERS)
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.startswith(prefixes):
                continue
            dest = (work / member.name).resolve()
            if not dest.is_relative_to(work) or ":" in member.name or "\\" in member.name:
                raise ValueError("Bad header member")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)


def member(path: Path, name: str) -> bytes:
    """Read a regular factory member."""
    from ext4 import Volume

    with path.open("rb") as stream:
        return Volume(stream).inode_at(name).open().read()


def assemble(inputs: dict[str, Path], work: Path, sdk: Path) -> dict[str, bytes]:
    """Build five native executables and collect stock payloads and declarations."""
    from ext4 import Volume
    from imu_profile import render

    clang = sdk / CLANG / "clang++.exe"
    system = inputs["quest_system.img"]
    ext = inputs["quest_system_ext.img"]
    vrx = inputs["vrx_system_b.img"]
    factory_config = member(inputs["vrx_persist.img"], "/slam/xr_device_config.json")
    data = {
        "etc/vrx-meta-imu.profile": render(inputs["vrx_persist.img"], inputs["vrx_vendor_b.img"]),
        "etc/init/vrx-meta-iad-service.rc": IAD_RC,
        "etc/init/vrx-powerstate-hal.rc": POWER_RC,
        "etc/init/vrx-devicecert-unavailable.rc": (HERE / "vrx_devicecert_unavailable.rc").read_bytes(),
        "bin/vrx-charger": charger(member(vrx, "/system/bin/charger"), factory_config),
    }
    for path in OUTPUTS:
        if path.startswith("lib64/libcvp"):
            data[path] = member(inputs["vrx_vendor_b.img"], "/" + path)
        elif path.startswith("lib64/vrx_qxr/"):
            data[path] = member(vrx, "/system/app/SnapdragonSpacesServices/lib/arm64/" + Path(path).name)
        elif path.startswith("priv-app/"):
            data[path] = member(inputs["vrx_system_ext_b.img"], "/" + path)

    distance = spacing(factory_config)
    extract_headers(inputs["aosp_vndk31_headers_2df3781.tar.gz"], work)
    with ZipFile(inputs["gsi_vndk_v30.apex"]) as archive:
        vndk = Volume(io.BufferedReader(io.BytesIO(archive.read("apex_payload.img"))))
        for name in ("libhidlbase.so", "libc++.so", "libutils.so", "libbase.so", "libcutils.so"):
            (work / name).write_bytes(vndk.inode_at("/lib64/" + name).open().read())
    for name in ("libsensor.so", "libfmq.so", "libhidltransport.so"):
        (work / name).write_bytes(member(system, "/system/lib64/" + name))
    iad = "vendor.oculus.hardware.sensors@1.0.so"
    power = "vendor.oculus.hardware.sensors_java@1.0.so"
    for name in (iad, power):
        (work / name).write_bytes(member(ext, "/lib64/" + name))
    common = ["--target=aarch64-linux-android32", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror"]
    platform = ["-fno-rtti", "-nostdinc++", "-nostdlib++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H"]
    hidl = ["-lhidlbase", "-lutils", "-lcutils", "-l:libc++.so", "-llog"]

    def include(names: tuple[str, ...]) -> list[str]:
        return [arg for entry in names for arg in ("-isystem", str(work / entry))]

    def compile_bin(name: str, args: list) -> None:
        exe = work / name
        env = dict(os.environ, TMP=str(work), TEMP=str(work))
        subprocess.run([clang, *common, *args, "-o", exe], check=True, cwd=work, env=env, timeout=300)
        data["bin/" + name] = exe.read_bytes()

    compile_bin("vrx-qxr-bootstrap", [
        f"-fmacro-prefix-map={sdk.as_posix()}={SDK_DIAGNOSTIC_PREFIX}",
        "-static-libstdc++", "-Wl,--no-undefined", "-lbinder_ndk", "-ldl", "-llog",
        HERE / "vrx_qxr_bootstrap.cpp", HERE / "vrx_qxr_bootstrap_main.cpp",
    ])
    compile_bin("vrx-powerstate-hal", [
        *platform, "-DVRX_START_TRACKING_ON_MOUNT", "-DVRX_DUAL_PROXIMITY", *include(HEADERS),
        "-L.", HERE / "vrx_powerstate_hal.cpp",
        f"-l:{power}", *hidl, "-landroid", "-lsensor",
    ])
    # Powerstate uses the NDK log stub. V245 and later builds link platform liblog.
    (work / "liblog.so").write_bytes(member(system, "/system/lib64/liblog.so"))
    compile_bin("vrx-meta-iad-service", [
        *platform, f"-ffile-prefix-map={work}={IAD_PREFIX}", *include(HEADERS + IAD_HEADERS),
        "-L.", HERE / "vrx_meta_iad_service.cpp", HERE / "vrx_meta_fmq_signal.cpp", f"-l:{iad}",
        *hidl, "-lfmq", f"-DVRX_FRUSTUM_DISTANCE_M={distance}", "-Wl,--no-undefined",
    ])
    compile_bin("vrx-devicecert-unavailable", [
        *platform, *include(HEADERS), "-L.", HERE / "vrx_devicecert_unavailable.cpp",
        "-lhidltransport", "-lhidlbase", "-lbase", "-lcutils", "-lutils", "-l:libc++.so",
        "-llog", "-Wl,--strip-all", "-Wl,--no-undefined",
    ])
    # V211 linked against the platform's own HIDL and libc++, not GSI VNDK.
    provider = "android.hardware.camera.provider@2.4.so"
    device = "android.hardware.camera.device@3.2.so"
    for name in ("libc++.so", "libhidlbase.so", "libutils.so", "libcamera_metadata.so", provider, device):
        (work / name).write_bytes(member(system, "/system/lib64/" + name))
    src = HERE / "camera_support"
    compile_bin("vrx-qxr-camera-check", [
        *platform, "-DVRX_NATIVE_CAMERA_LIMITS_CHECK", f"-ffile-prefix-map={src}=/vrx-rom",
        *include(HEADERS + CAM_HEADERS), src / "vrx_qxr_camera_check.cpp", src / "vrx_qvr_camera.cpp",
        src / "vrx_native_camera_limits.cpp", "-L.", "-l:libc++.so", "-lhidlbase", "-lutils",
        "-llog", "-ldl", "-lcamera_metadata", f"-l:{provider}", f"-l:{device}", "-Wl,--no-undefined",
    ])
    return data


def source_hashes() -> dict[str, str]:
    return {p.relative_to(HERE).as_posix(): sha_file(p) for p in sorted(HERE.rglob("*"))
            if p.suffix in (".h", ".cpp", ".rc", ".py")}


def verify_service_elf(name: str, buf: bytes) -> None:
    """Require a little-endian Android arm64 ELF with valid load segments."""
    import struct

    if len(buf) < 64 or buf[:7] != b"\x7fELF\x02\x01\x01" or buf[16:20] != b"\x03\0\xb7\0":
        raise ValueError(f"Invalid ARM64 service ELF: {name}")
    entry, phoff = struct.unpack_from("<QQ", buf, 24)
    size, count = struct.unpack_from("<HH", buf, 54)
    if size != 56 or not count or phoff + count * size > len(buf):
        raise ValueError(f"Invalid ELF program headers: {name}")
    executable = False
    for i in range(count):
        kind, flags, off, addr, _, filesz, memsz, _ = struct.unpack_from("<II6Q", buf, phoff + size * i)
        if kind != 1:
            continue
        if off + filesz > len(buf) or filesz > memsz:
            raise ValueError(f"Invalid service load segment: {name}")
        if flags & 1 and filesz and (name.endswith(".so") or (entry and addr <= entry < addr + filesz)):
            executable = True
    if not executable:
        raise ValueError(f"Missing executable segment or entry point: {name}")


def verify_outputs(data: dict[str, bytes]) -> dict:
    """Validate every member before publishing any output."""
    if data.keys() != OUTPUTS.keys():
        raise ValueError("Missing or unexpected output")
    report = {p: {"bytes": len(buf), "sha256": hashlib.sha256(buf).hexdigest()} for p, buf in data.items()}
    for p, buf in data.items():
        if OUTPUTS[p] is None:
            verify_service_elf(p, buf)
    failed = {p: row for p, row in report.items() if OUTPUTS[p] is not None and row["sha256"] != OUTPUTS[p]}
    if failed:
        raise ValueError(f"Unexpected native service output: {failed}")
    return report


def main() -> int:
    """Compile in a fresh temporary directory and emit verified members under out/."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    sdk = args.sdk_root.resolve()
    output = args.output_dir.resolve()
    if not output.is_relative_to(ROOT / "out") or output.exists():
        raise ValueError("Choose a new output directory under out/")
    inputs = verify_inputs(sdk)
    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(LOCAL))
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="native_", dir=ROOT / "out") as scratch:
        data = assemble(inputs, Path(scratch), sdk)
        report = verify_outputs(data)
    output.mkdir()
    for name, buf in data.items():
        dest = output / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(buf)
    receipt = {
        "scope": "SYSTEM_EXT_B native services and locked factory members only",
        "sources": source_hashes(),
        "tools": TOOLS,
        "members": report,
    }
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(data)} members: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
