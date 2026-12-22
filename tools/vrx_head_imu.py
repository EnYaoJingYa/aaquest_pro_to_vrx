"""Build the v74 IImu provider using the VRX vendor ABI and the unit's optical rig."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from ext4 import Volume
from vrx_ext4 import attrs
from vrx_hidl import check_dispatch, headers
from vrx_native import SOURCE, ndk
from vrx_sources import BOARD, PRO, Sources, factory

NAME = "vrx-imu"
PROGRAM = "/bin/hw/" + NAME
PROFILE = "/etc/vrx-imu.json"
PACKAGE = "vendor.oculus.hardware.sensors"
TRANSPORT = PACKAGE + "@1.0.so"
LIB = "/lib64/" + TRANSPORT
IMU_METHODS = (("getProperties", 0x11213c), ("prepareStream", 0x112438),
               ("streamControl", 0x112630), ("configureStream", 0x1127d4))


def compile_service(work: Path, sources: Sources) -> tuple[bytes, dict]:
    """Use VNDK 30 for the vendor process, keeping the v74 transport intact."""
    ndk.verify_local()
    tools = ndk.SDK / ndk.LLVM / "bin"
    includes = headers(sources, work)
    with zipfile.ZipFile(sources.source(factory.APEX)) as apex:
        with io.BufferedReader(io.BytesIO(apex.read("apex_payload.img"))) as image:
            vndk = Volume(image)
            for name in ("libhidlbase.so", "libutils.so", "libcutils.so", "libc++.so", "libfmq.so", "libbase.so"):
                with vndk.inode_at("/lib64/" + name).open() as stream:
                    (work / name).write_bytes(stream.read())
    (work / "liblog.so").write_bytes(sources.read(PRO, "system", "/system/lib64/liblog.so"))
    (work / "libssc.so").write_bytes(sources.read(BOARD, "vendor", "/lib64/libssc.so"))
    transport = sources.read(PRO, "odm", LIB)
    (work / TRANSPORT).write_bytes(transport)
    binary = work / NAME
    args = [tools / "clang++.exe", "--target=aarch64-linux-android30", "-std=c++20", "-O2",
            "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++", "-nostdlib++",
            "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H", "-fPIE", "-pie",
            "-Wl,--no-undefined,-z,relro,-z,now,--pack-dyn-relocs=none", *includes, "-L.",
            SOURCE / "vrx_queue_signal.cpp",
            SOURCE / "vrx_imu_service.cpp", SOURCE / "vrx_imu.cpp", SOURCE / "vrx_ssc.cpp",
            "-l:" + TRANSPORT, "-lssc", "-lfmq", "-lhidlbase", "-lutils", "-lcutils", "-lbase",
            "-l:libc++.so", "-llog", "-o", binary]
    subprocess.run(args, cwd=work, check=True, timeout=300, env=dict(os.environ, TMP=str(work), TEMP=str(work)))
    return binary.read_bytes(), check_dispatch(tools, binary, transport, "ImuService", IMU_METHODS)


def calibration(sources: Sources, config: dict) -> bytes:
    """Supply raw body samples and express their factory correction once in the v74 profile."""
    from datetime import datetime, timezone
    from vrx_calibration import BODY, FLIP, compose, from_axis_angle, inverse, read_rig, rigid, vector
    from vrx_inspect import camera_profile, sensor_registry

    board = sources.read(BOARD, "vendor", "/etc/qvr/cfg/356/1/65536/trinity.txt")
    sensor_registry(sources, board)
    if camera_profile(board, config)["declared_head_imu_hz"] != 1000:
        raise ValueError("Review SSC axes and sample rates")
    # Establish the optical-to-display convention via the independent camera path.
    read_rig(sources, camera_profile(board, config))
    with sources.source(factory.PERSIST).open("rb") as stream:
        volume = Volume(stream)
        node = volume.inode_at("/slam/device_calibration.xml")
        with node.open() as xml:
            state = ET.fromstring(xml.read()).find("SFConfig/Stateinit").attrib
        with volume.inode_at("/slam/xr_device_config.json").open() as file:
            device = json.loads(file.read(), object_pairs_hook=factory.unique_fields)
        stamp = int(node.i_mtime)
    imu_from_display = rigid(vector(device["extrinsic"]["IMU2DisplayMat4"], 16))
    display_from_body = rigid(compose(inverse(imu_from_display), compose(FLIP, BODY)))

    def axis(kind):
        x, y, z = [1.0 + v for v in vector(state["k" + kind], 3)]
        xy, xz, yz = vector(state["n" + kind], 3)
        if min(x, y, z) <= 0:
            raise ValueError("Invalid sensor scale")
        # Inverse of the native upper-triangular scale and non-orthogonality matrix.
        matrix = (1/x, -xy/(x*y), (xy*yz-xz*y)/(x*y*z), 0,
                  0, 1/y, -yz/(y*z), 0, 0, 0, 1/z, 0)
        if kind == "g":
            matrix = compose(from_axis_angle(vector(state["ombg"], 3), (0, 0, 0)), matrix)
        bias = vector(state["wBias" if kind == "g" else "aBias"], 3)
        return {"Model": "Linear", "Offset": {"Model": "Constant", "ConstantOffset": bias},
                "RectificationMatrix": [v for i, v in enumerate(matrix) if i % 4 != 3]}

    props = dict(line.split("=", 1) for line in sources.read(BOARD, "vendor", "/build.prop").decode().splitlines()
                 if line.startswith("ro.vendor.") and "=" in line)
    document = {
        "FileFormat": {"Version": "1", "UnixTime": stamp,
                       "Timestamp": datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")},
        "Device": {"DeviceType": device["device"], "SerialNumber": device["serialNumber"],
                   "BuildType": props["ro.vendor.build.type"], "BuildSubType": props["ro.vendor.build.version.incremental"]},
        "ImuCalibration": [{"Id": 0, "SensorType": "icm4x6xx", "DeviceFromImu": [*display_from_body, 0, 0, 0, 1],
                            "Accelerometer": axis("a"), "Gyroscope": axis("g")}],
    }
    return json.dumps(document, allow_nan=False, separators=(",", ":")).encode()


MANIFEST = "/etc/vintf/manifest/vrx-imu.xml"
RC = "/etc/init/vrx-imu.rc"
CONTEXTS = {
    "file": [(b"/vendor/bin/hw/vrx-imu", b"vrx_imu_exec"), (rb"/vendor/etc/vrx-imu\.json", b"vrx_imu_profile")],
    "hwservice": [(PACKAGE.encode() + b"::IImu", b"vrx_imu_hwservice")],
}


def manifest(sources: Sources) -> bytes:
    """Keep only the instance actually served by this process."""
    root = ET.fromstring(sources.read(PRO, "odm", "/etc/vintf/manifest/" + PACKAGE + "@1.0-service.xml"))
    hal, = root.findall("hal")
    for interface in hal.findall("interface"):
        if interface.findtext("name") != "IImu":
            hal.remove(interface)
    imu, = hal.findall("interface")
    if (hal.findtext("transport") != "hwbinder" or hal.findtext("version") != "1.0"
            or imu.findtext("instance") != "default" or hal.findall("fqname")):
        raise ValueError("Review Pro sensor manifest")
    ET.indent(root)
    return ET.tostring(root) + b"\n"


def install(fs, sources: Sources, config: dict) -> dict:
    with tempfile.TemporaryDirectory(dir=fs.work, prefix="imu-") as stage:
        data, slots = compile_service(Path(stage), sources)
    fs.write(PROGRAM, data, (0, 2000, 0o100755, b"u:object_r:vrx_imu_exec:s0\0"))
    fs.write(PROFILE, calibration(sources, config), (0, 1000, 0o100440, b"u:object_r:vrx_imu_profile:s0\0"))
    fs.write(LIB, sources.read(PRO, "odm", LIB), attrs(fs.volume.inode_at("/lib64/libssc.so")))
    fs.write(MANIFEST, manifest(sources), attrs(fs.volume.inode_at("/etc/vintf/manifest/power.xml")))
    fs.write(RC, (SOURCE / "vrx-imu.rc").read_bytes(), attrs(fs.volume.inode_at("/etc/init/qvrd_vndr.rc")))
    return {"v74_dispatch_slots": slots, "provider": PROGRAM, "transport": LIB, "sensor_data_verified": False,
            "registration_verified": False, "axis_convention_verified_on_device": False}
