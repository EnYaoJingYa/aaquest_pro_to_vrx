"""Build the Quest ICameraProvider service for the S1154 camera rig."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from ext4 import Volume
from vrx_abi import symbols
from vrx_calibration import (
    compose,
    error,
    from_state,
    inverse,
    read_rig,
    rigid,
    vector,
)
from vrx_ext4 import attrs
from vrx_hidl import headers
from vrx_inspect import camera_profile
from vrx_native import SOURCE, ndk
from vrx_sources import BOARD, PRO, Sources, factory, machine

NAME = "vrx-camera"
PROGRAM = "/bin/" + NAME
RC = "/etc/init/" + NAME + ".rc"
QVR_DIR = "/lib64/vrx_camera"
QVR_NAME = "libqvrcamera_client.qti.so"
QVR_LIB = QVR_DIR + "/" + QVR_NAME
TRANSPORT = "vendor.oculus.hardware.sensors@1.0.so"
PROVIDER = "vendor.oculus.hardware.sensors@1.0::ICameraProvider"
QVR_SHA256 = "6e30ef6f0505f5db12a7d28cc8baf715c618d27eb9e2a8ac2d878ad24e06ebf7"
CALIBRATION_SERVER = "/bin/calibrationserver"
CALIBRATION_WRAPPER = "/lib64/libvrsensors-hidlwrapper.so"
CALIBRATION_SERVER_TEXT = (
    b"worldTracking",
    b"loadCalibration(%s) failed: No headset camera streams found",
    b"loadCalibration(%s) failed: No CameraProperties found for CameraId %u",
    b"HMDCalibration",
    b"camera_calibration.json",
)
CALIBRATION_WRAPPER_EXPORTS = (
    "_ZN3OVR7Sensors11HidlWrapper14CameraProvider13getPropertiesEv",
    "_ZN3OVR7Sensors11HidlWrapper14CameraProvider18getStreamByPurposeE"
    "RKNSt3__112basic_stringIcNS3_11char_traitsIcEENS3_9allocatorIcEEEESB_SB_",
)
CONTEXTS = {
    "file": [
        (b"/system_ext/bin/vrx-camera", b"vrx_camera_exec"),
        (rb"/system_ext/lib64/vrx_camera/libqvrcamera_client\.qti\.so",
         b"vrx_camera_qvr_lib"),
    ],
    "hwservice": [
        (b"vendor.oculus.hardware.sensors::ICameraProvider",
         b"vrx_camera_hwservice"),
    ],
}

PROVIDER_METHODS = (
    "getProperties",
    "getCalibrationData",
    "applyMuxModeByName",
    "applyMuxMode",
    "registerMuxModeTransitionCallback",
    "getStream",
    "getStreamByPurpose",
    "getStreamController",
    "controlStreams",
    "getUtilityFrequency",
    "setUtilityFrequency",
    "setMipiClockRate",
    "getChannels",
    "setChannels",
    "setFrameRate",
    "getRawImageMode",
    "getCameraMuxModeConfig",
    "getPurposeMetadata",
)

STREAM_METHODS = (
    "getMetadata",
    "writeSessionOcalData",
    "prepareStream",
    "getConfiguration",
    "setConfigUpdateHandling",
    "streamControl",
    "startOverridingExposureSettings",
    "stopOverridingExposureSettings",
    "setExposureGain",
    "setPhaseOffset",
    "setCameraSyncMode",
    "setResolution",
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def quat_multiply(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def quat_axis(axis: int, degrees: float):
    half = math.radians(degrees) / 2.0
    q = [0.0, 0.0, 0.0, math.cos(half)]
    q[axis] = math.sin(half)
    return tuple(q)


def quat_matrix(q):
    x, y, z, w = q
    return (
        1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), 0.0,
        2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), 0.0,
        2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), 0.0,
    )


def quat_from_rigid(m):
    r00, r01, r02 = m[0], m[1], m[2]
    r10, r11, r12 = m[4], m[5], m[6]
    r20, r21, r22 = m[8], m[9], m[10]
    trace = r00 + r11 + r22
    if trace > 0:
        s = math.sqrt(trace + 1.0) * 2.0
        q = ((r21 - r12) / s, (r02 - r20) / s, (r10 - r01) / s, 0.25 * s)
    elif r00 > r11 and r00 > r22:
        s = math.sqrt(1.0 + r00 - r11 - r22) * 2.0
        q = (0.25 * s, (r01 + r10) / s, (r02 + r20) / s, (r21 - r12) / s)
    elif r11 > r22:
        s = math.sqrt(1.0 + r11 - r00 - r22) * 2.0
        q = ((r01 + r10) / s, 0.25 * s, (r12 + r21) / s, (r02 - r20) / s)
    else:
        s = math.sqrt(1.0 + r22 - r00 - r11) * 2.0
        q = ((r02 + r20) / s, (r12 + r21) / s, 0.25 * s, (r10 - r01) / s)
    norm = math.sqrt(sum(v * v for v in q))
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError("Invalid camera quaternion")
    q = tuple(v / norm for v in q)
    if error(quat_matrix(q), (r00, r01, r02, 0, r10, r11, r12, 0,
                              r20, r21, r22, 0)) > 1e-6:
        raise ValueError("Camera quaternion does not reconstruct rig rotation")
    return q


def transform_from_quat(q, t):
    r = quat_matrix(q)
    return rigid(tuple(t[i] if j == 3 else r[4 * i + j]
                       for i in range(3) for j in range(4)))


def half_away(value: float) -> int:
    return int(math.floor(value + 0.5)) if value >= 0 else int(math.ceil(value - 0.5))


def mux_catalog(sources: Sources) -> bytes:
    config = json.loads(
        sources.read(PRO, "odm", "/etc/cameramuxmode/configv2.json"))

    def exactly_one(items, name):
        found = [item for item in items if item["name"] == name]
        if len(found) != 1:
            raise ValueError("Missing or duplicate mode/purpose: " + name)
        return found[0]

    if config.get("version") != 3:
        raise ValueError("Unexpected camera mux catalog version")
    tracking = config["cameraSystems"]["worldTracking"]
    mode = exactly_one(tracking["modes"], "handTracking")
    idle = exactly_one(tracking["modes"], "selfTrackedControllerTracking")
    ruby = exactly_one(tracking["modes"], "rubyTracking")
    layout = tracking["configurations"]["default"]
    if (mode["configuration"] != "default" or
            mode["frameTags"] != [1, 0, 1, 0] or
            layout["slots"] != [
                {"label": f"{index}:0", "cameraIds": [0, 1, 2, 3]}
                for index in range(4)]):
        raise ValueError("Unexpected Quest camera schedule layout")
    expected = ("iot", "hand", "object", "iobt", "mr_monochrome", "active_slots")
    expected_slots = ([0, 2], [0, 2], [1], [0, 2], [0, 2], [0, 1, 2])
    purposes = [dict(exactly_one(mode["purposes"], name)) for name in expected]
    if any(purpose["slots"] != list(slots)
           for purpose, slots in zip(purposes, expected_slots, strict=True)):
        raise ValueError("Unexpected Quest purpose slots")
    if purposes[4].get("cameraIds") != [0, 1]:
        raise ValueError("Unexpected monochrome camera filter")
    infrared = exactly_one(ruby["purposes"], "constellation")
    if (ruby["configuration"] != mode["configuration"] or
            ruby["frameTags"] != mode["frameTags"] or
            infrared != {"name": "constellation", "slots": [1]} or
            ruby["capabilities"]["constellation_led"]["slots"] != [1]):
        raise ValueError("Unexpected controller exposure schedule")
    idle_hands = exactly_one(idle["fidelities"], "hands")["levelRange"]
    hands = exactly_one(mode["fidelities"], "hands")["levelRange"]
    iot = exactly_one(mode["fidelities"], "iot")
    if (idle_hands != [0, 0] or hands != [1, 4] or iot["levelRange"] != [2, 5]):
        raise ValueError("Unexpected Quest fidelity ranges")
    pulses = [slot for slot, tag in enumerate(mode["frameTags"]) if tag == 0]
    automatic = purposes[0]["slots"]
    layout_slots = {"object": automatic,
                    "active_slots": list(range(len(mode["frameTags"])))}
    purposes = [{**purpose, "slots": layout_slots.get(purpose["name"], purpose["slots"])}
                for purpose in purposes]
    purposes.append({**infrared, "slots": pulses})
    purposes.append({"name": "ambient_controller", "slots": automatic})
    if len(purposes) != 8 or len({item["name"] for item in purposes}) != 8:
        raise ValueError("Camera mux catalog contains duplicate or missing purposes")
    fidelities = [
        {"name": "hands", "levelRange": [idle_hands[0], hands[1]]},
        iot,
        {"name": "constellation", "levelRange": [0, 4]},
    ]
    for name in ("keyboard", "scene_reconstruction", "iobt"):
        fidelities.append({"name": name, "levelRange": [0, 0]})
    base = {
        "name": "handTracking",
        "configuration": "default",
        "purposes": purposes,
        "controlPurposes": [],
        "frameTags": mode["frameTags"],
        "capabilities": {"constellation_led": {"slots": pulses}},
        "fidelities": fidelities,
    }
    combined = dict(base)
    combined["name"] = "handsAndControllers"
    combined["fidelities"] = [
        {**feature, "levelRange": [1, feature["levelRange"][1]]}
        if feature["name"] in {"hands", "constellation"} else feature
        for feature in fidelities
    ]
    catalog = {
        "version": config["version"],
        "cameraSystems": {
            "worldTracking": {
                "niceEnabled": tracking["niceEnabled"],
                "configurations": {"default": layout},
                "modes": [base, combined],
            }
        },
    }
    return json.dumps(catalog, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def calibration_profile(sources: Sources) -> dict:
    board = sources.read(BOARD, "vendor", "/etc/qvr/cfg/356/1/65536/trinity.txt")
    profile = camera_profile(board, machine())
    tracking_rate = int(profile["streams"]["tracking"]["res"].split()[2])
    ctrl_rate = int(profile["streams"]["ctrl-tracking"]["res"].split()[2])
    if tracking_rate not in (50, 60) or tracking_rate != ctrl_rate:
        raise ValueError("Unsupported worldTracking declared frame rate")
    read_rig(sources, profile)
    with sources.source(factory.PERSIST).open("rb") as stream:
        volume = Volume(stream)
        node = volume.inode_at("/slam/device_calibration.xml")
        with node.open() as handle:
            root = ET.fromstring(handle.read())
        with volume.inode_at("/slam/xr_device_config.json").open() as handle:
            device = json.loads(handle.read(), object_pairs_hook=factory.unique_fields)
        modified = int(node.i_mtime)
    state = root.find("SFConfig/Stateinit")
    if state is None:
        raise ValueError("Missing tracking reference calibration")
    body_from_reference = from_state(state.attrib)
    frustum = device["frustum"]
    left_pos = vector(frustum["leftFrustumPosition"], 3)
    right_pos = vector(frustum["rightFrustumPosition"], 3)
    left_rot = vector(frustum["leftFrustumRotation"], 4)
    right_rot = vector(frustum["rightFrustumRotation"], 4)
    if (not left_pos[0] < 0 < right_pos[0] or
            left_pos[0] != -right_pos[0] or
            left_pos[1:] != (0.0, 0.0) or right_pos[1:] != (0.0, 0.0) or
            left_rot != (0.0, 0.0, 0.0, 1.0) or right_rot != left_rot):
        raise ValueError("Unexpected nominal CPF frustum")
    cpf_from_head = (-left_rot[0], -left_rot[1], -left_rot[2], left_rot[3])
    head_origin = tuple(-(a + b) / 2.0
                        for a, b in zip(left_pos, right_pos, strict=True))
    device_from_head = transform_from_quat(cpf_from_head, head_origin)
    sensor = device["sensor"]
    orientation = vector(sensor["sensorOrientationCorrect"], 3)
    head_offset = vector(sensor["sensorHeadOffset"], 3)
    q_head_body = quat_multiply(
        quat_multiply(quat_axis(0, orientation[0]), quat_axis(1, orientation[1])),
        quat_axis(2, orientation[2] - 90.0))
    head_from_body = transform_from_quat(q_head_body, tuple(-v for v in head_offset))
    device_from_body = compose(device_from_head, head_from_body)

    names = (
        "trackingA", "trackingB", "ctrl-trackingA", "ctrl-trackingB",
        "rgb-left", "rgb-right",
    )
    cameras = root.findall("Camera")
    if tuple(cam.get("cam_name") for cam in cameras) != names:
        raise ValueError("Unexpected factory camera order")
    lenses, color_lenses = [], []
    for index, camera in enumerate(cameras):
        optics = camera.find("Calibration").attrib
        width, height = map(int, optics["size"].split())
        focal = vector(optics["focal_length"], 2)
        principal = vector(optics["principal_point"], 2)
        radial = vector(optics["radial_distortion"], 6)
        rgb = index >= 4
        expected_size = (2460, 2460) if rgb else (640, 480)
        if (radial[4:] != (0.0, 0.0) or (width, height) != expected_size or
                optics["model"] != "FISHEYE_4_PARAMETERS"):
            raise ValueError("Unexpected OV7251 optical calibration")
        rig_attrib = camera.find("Rig").attrib
        rotation = vector(rig_attrib["rowMajorRotationMat"], 9)
        translation = vector(rig_attrib["translation"], 3)
        camera_from_reference = rigid(tuple(
            translation[i] if j == 3 else rotation[3 * i + j]
            for i in range(3) for j in range(4)))
        camera_from_body = compose(camera_from_reference,
                                   inverse(body_from_reference))
        device_from_camera = compose(device_from_body, inverse(camera_from_body))
        q = quat_from_rigid(device_from_camera)
        delta, = vector(camera.find("TimeAlignment").attrib["delta"], 1)
        lens = {
            "label": f"cam{index}",
            "name": names[index],
            "width": width,
            "height": height,
            "focal": focal,
            "center": principal,
            "radial": radial[:4],
            "q": q,
            "t": (device_from_camera[3], device_from_camera[7],
                  device_from_camera[11]),
            "alignment_ns": half_away(delta * 1e9),
        }
        if rgb:
            shutter = camera.find("RollingShutter")
            if shutter is None or shutter.get("isRollingShutter") != "true":
                raise ValueError("Missing rolling shutter for a color camera")
            line_seconds, = vector(shutter.attrib["linetime"], 1)
            readout_ns = round(line_seconds * (height - 1) * 1e9)
            if not (0 < line_seconds * (height - 1) < 1 / 90) or not readout_ns:
                raise ValueError("Invalid 90 Hz rolling shutter for a color camera")
            lens["readout_ns"] = readout_ns
            color_lenses.append(lens)
        else:
            lenses.append(lens)

    def color_module(path: str) -> tuple[float, float, float]:
        data = sources.read(BOARD, "vendor", path)
        table, = struct.unpack_from("<I", data, 152)
        start, _, _, payload = struct.unpack_from("<4Q", data, table + 8)
        if struct.unpack_from("<8Qd", data, payload + 0x2A0) != (
                2460, 2460, 8, 8, 8, 8, 1, 1288, 0.7):
            raise ValueError("Unexpected S5KJD1SP array or pixel pitch")
        count, field = struct.unpack_from("<QQ", data, payload + 760)
        row = struct.unpack_from("<Q32s8I", data, start + 72 * (field - 1))
        if (count != 1 or row[0] != field or
                row[1].rstrip(b"\0") != b"noiseCoefficent" or row[-2] != 32):
            raise ValueError("Unexpected S5KJD1SP noise data")
        coefficients = struct.unpack_from("<4d", data, payload + row[-4])
        if coefficients != (
                1.504952e-06, 1.444901e-05, 6.742849e-12, 6.392815e-07):
            raise ValueError("Unexpected S5KJD1SP noise profile")
        return 0.0007, coefficients[0], coefficients[1]

    color_modules = (
        "/lib64/camera/com.qti.sensormodule.cmk_s5kjd1sp_xr_2.bin",
        "/lib64/camera/com.qti.sensormodule.cmk_s5kjd1sp_xr_3.bin",
    )
    if len(color_lenses) != len(color_modules):
        raise ValueError("Expected two VRX color cameras")
    for lens, path in zip(color_lenses, color_modules, strict=True):
        pixel_mm, shot_noise, read_noise = color_module(path)
        lens["pixel_mm"] = pixel_mm
        lens["shot_noise"] = shot_noise
        lens["read_noise"] = read_noise
    return {
        "serial": str(root.get("deviceUID")),
        "unix_time": modified,
        "timestamp": datetime.fromtimestamp(modified, timezone.utc)
                             .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "lenses": lenses,
        "color_lenses": color_lenses,
        "catalog": mux_catalog(sources),
        "frame_rate_hz": tracking_rate,
    }


def factory_header(profile: dict) -> bytes:
    serial = json.dumps(profile["serial"], ensure_ascii=True)
    timestamp = json.dumps(profile["timestamp"], ensure_ascii=True)
    catalog = profile["catalog"].decode("ascii")
    if ")VRX\"" in catalog:
        raise ValueError("Unexpected camera catalog delimiter")
    lines = [
        "#pragma once",
        "#include <cstdint>",
        "namespace vrx::camera_factory {",
        "struct Lens {",
        "    const char* label;",
        "    const char* native_name;",
        "    uint32_t width;",
        "    uint32_t height;",
        "    double focal_x, focal_y, center_x, center_y;",
        "    double radial[4];",
        "    double q[4];",
        "    double t[3];",
        "    int64_t alignment_ns;",
        "};",
        "struct ColorLens {",
        "    const char* label;",
        "    const char* native_name;",
        "    uint32_t width;",
        "    uint32_t height;",
        "    double focal_x, focal_y, center_x, center_y;",
        "    double radial[4];",
        "    double q[4];",
        "    double t[3];",
        "    int64_t alignment_ns;",
        "    uint64_t readout_ns;",
        "    double pixel_mm;",
        "    double shot_noise;",
        "    double read_noise;",
        "};",
        f"inline constexpr char kDeviceSerial[] = {serial};",
        f"inline constexpr char kCalibrationTimestamp[] = {timestamp};",
        f"inline constexpr int64_t kCalibrationUnixTime = {profile['unix_time']};",
        "inline constexpr uint32_t kOrientations[4] = {2, 4, 1, 1};",
        f"inline constexpr uint32_t kFrameRateHz = {profile['frame_rate_hz']};",
        "inline constexpr Lens kLenses[4] = {",
    ]
    for lens in profile["lenses"]:
        lines.append(
            "    {" + json.dumps(lens["label"]) + ", " +
            json.dumps(lens["name"]) + ", " +
            f'{lens["width"]}, {lens["height"]}, ' +
            ", ".join(repr(value) for value in lens["focal"]) + ", " +
            ", ".join(repr(value) for value in lens["center"]) + ", {" +
            ", ".join(repr(value) for value in lens["radial"]) + "}, {" +
            ", ".join(repr(value) for value in lens["q"]) + "}, {" +
            ", ".join(repr(value) for value in lens["t"]) + "}, " +
            str(lens["alignment_ns"]) + "},")
    lines += [
        "};",
        "inline constexpr ColorLens kColorLenses[2] = {",
    ]
    for lens in profile["color_lenses"]:
        lines.append(
            "    {" + json.dumps(lens["label"]) + ", " +
            json.dumps(lens["name"]) + ", " +
            f'{lens["width"]}, {lens["height"]}, ' +
            ", ".join(repr(value) for value in lens["focal"]) + ", " +
            ", ".join(repr(value) for value in lens["center"]) + ", {" +
            ", ".join(repr(value) for value in lens["radial"]) + "}, {" +
            ", ".join(repr(value) for value in lens["q"]) + "}, {" +
            ", ".join(repr(value) for value in lens["t"]) + "}, " +
            f'{lens["alignment_ns"]}, {lens["readout_ns"]}, ' +
            f'{lens["pixel_mm"]!r}, {lens["shot_noise"]!r}, ' +
            f'{lens["read_noise"]!r}}},')
    lines += [
        "};",
        'inline constexpr char kMuxCatalog[] = R"VRX(' + catalog + ')VRX";',
        "}  // namespace vrx::camera_factory",
        "",
    ]
    return "\n".join(lines).encode("ascii")


def check_qvr_abi(sources: Sources) -> dict:
    path = "/lib64/" + QVR_NAME
    data = sources.read(BOARD, "vendor", path)
    if digest(data) != QVR_SHA256:
        raise ValueError("Unlocked S1154 QVR client")
    _, exports = symbols(data)
    required = {
        "getQvrCameraClientInstance",
        "getQvrCameraDeviceInstance",
        "_ZN13QVRClientImpl30GetRingBufferLayoutFromServiceE15qvr_ring_buf_id"
        "P29qvrservice_ring_buffer_desc_t",
        "_ZN21QVRCameraDeviceClient18SetExposureAndGainEmi",
        "_ZN21QVRCameraDeviceClient16GetFrameParamNumEP17qvrcamera_frame_t"
        "21QVRCAMERA_FRAME_PARAMhPv",
        "_ZN21QVRCameraDeviceClient13GetPropertiesEP27XrCameraDevicePropertiesQTIb",
        "_ZN21QVRCameraDeviceClient10GetFrameExEPK32XrCameraFrameRequestInfoInputQTI"
        "P33XrCameraFrameRequestInfoOutputQTIi",
    }
    if not required.issubset(exports):
        raise ValueError("Missing QVR camera extension entry")
    # The vendor GetFrame stores shared frame+0x188 (primary ISO) into
    # native qvrcamera_frame_t+0x34 (format_metadata+8 in NativeFrame).
    if struct.unpack_from("<II", data, 0x35c60) != (0xb9418908, 0xb90036a8):
        raise ValueError("QVR primary sensitivity layout changed")
    # getQvrCameraClientInstance returns {version=8, ops=&camera_client_ops}.
    # The pinned S1154 test uses AttachCamera at +0x18 directly; enumeration
    # at +0x58 is not valid before the first camera attachment.
    # .data has VMA 0x54608 and file offset 0x53608 in the locked library.
    ops = 0x53618
    if (struct.unpack_from("<I", data, 0x53608)[0] != 8 or
            struct.unpack_from("<Q", data, ops + 0x18)[0] != 0x506B8 or
            struct.unpack_from("<Q", data, ops + 0x58)[0] != 0x506E8):
        raise ValueError("QVR camera client operations changed")
    device_ops = 0x53848
    expected_device_ops = {
        0x00: 0x506FC,  # Attach/DetachCamera
        0x08: 0x507B8,  # GetCameraState
        0x18: 0x507D4,  # GetParameter
        0x38: 0x50788,  # Start
        0x40: 0x5078C,  # Stop
        0x48: 0x50798,  # GetCurrentFrameNumber
        0x50: 0x50718,  # SetExposureAndGain
        0x58: 0x507A0,  # GetFrame
        0x60: 0x507A8,  # ReleaseFrame
        0x90: 0x50758,  # GetProperties
        0xB0: 0x50740,  # GetFrameParamNum
        0xC8: 0x507C8,  # GetFrameEx
    }
    for offset, address in expected_device_ops.items():
        if struct.unpack_from("<Q", data, device_ops + offset)[0] != address:
            raise ValueError(f"QVR camera device operation changed at +0x{offset:x}")
    source = (SOURCE / "vrx_qvr_camera.cpp").read_bytes()
    start = source.index(b"int Camera::Start(const char* name) {")
    end = source.index(b"\nint Camera::CaptureStatus()", start)
    attach = source[start:end]
    if b"client_ops_->attach(client_, name)" not in attach or b"List(" in attach:
        raise ValueError("QVR camera start must attach before enumeration")
    return {
        "path": path,
        "sha256": digest(data),
        "bytes": len(data),
        "required_exports": sorted(required),
        "primary_iso_offset": 0x34,
        "client_api_version": 8,
        "attach_ops_offset": 0x18,
        "enumerate_ops_offset": 0x58,
        "device_ops": {f"0x{offset:02x}": f"0x{address:x}"
                       for offset, address in expected_device_ops.items()},
        "start_order": "attach-before-enumeration",
    }


def check_calibration_consumer(sources: Sources) -> dict:
    """Keep the exact original calibration-server entry points under build review."""
    server = sources.read(PRO, "system_ext", CALIBRATION_SERVER)
    wrapper = sources.read(PRO, "system_ext", CALIBRATION_WRAPPER)
    missing_text = [value.decode("ascii") for value in CALIBRATION_SERVER_TEXT
                    if value not in server]
    if missing_text:
        raise ValueError("Calibration-server contract strings changed: " +
                         ", ".join(missing_text))
    _, exports = symbols(wrapper)
    missing_exports = sorted(set(CALIBRATION_WRAPPER_EXPORTS).difference(exports))
    if missing_exports:
        raise ValueError("Calibration wrapper consumer changed: " +
                         ", ".join(missing_exports))
    return {
        "server": CALIBRATION_SERVER,
        "server_sha256": digest(server),
        "required_root_and_error_text": [value.decode("ascii")
                                         for value in CALIBRATION_SERVER_TEXT],
        "wrapper": CALIBRATION_WRAPPER,
        "wrapper_sha256": digest(wrapper),
        "required_wrapper_exports": list(CALIBRATION_WRAPPER_EXPORTS),
        "calls": ["createCameraProvider", "getProperties", "getStreamByPurpose",
                  "getCalibrationData", "getMetadata", "prepareStream"],
        "runtime_parse_verified": False,
    }


def check_dispatch(tools: Path, binary: bytes, transport: bytes,
                   work: Path) -> dict:
    path = work / "_camera_dispatch.tmp"
    path.write_bytes(binary)
    try:
        names = subprocess.check_output(
            [tools / "llvm-nm.exe", "-nC", path], text=True, errors="replace")
        relocs = subprocess.check_output(
            [tools / "llvm-readelf.exe", "-r", path], text=True, errors="replace")
    finally:
        path.unlink(missing_ok=True)
    targets = {
        int(address, 16): int(target, 16)
        for address, target in re.findall(
            r"(?m)^([0-9a-f]+)\s+[0-9a-f]+\s+R_AARCH64_RELATIVE\s+([0-9a-f]+)$",
            relocs)
    }
    slots = {}
    for owner, methods in (("CameraProvider", PROVIDER_METHODS),
                           ("CameraStream", STREAM_METHODS)):
        vtable, = re.findall(
            r"(?m)^([0-9a-f]+) d vtable for .*::" + owner + "$", names)
        address_point = int(vtable, 16) + 24
        owner_methods = {}
        for index, method in enumerate(methods):
            slot = 0x68 + index * 8
            found = re.findall(
                r"(?m)^([0-9a-f]+) t .*::" + owner + "::" + method + r"\(", names)
            if len(found) != 1:
                raise ValueError("Missing provider method " + owner + "::" + method)
            if targets.get(address_point + slot) != int(found[0], 16):
                raise ValueError("Camera vtable mismatch " + owner + "::" + method)
            owner_methods[method] = slot
        slots[owner] = owner_methods
    if (struct.unpack_from("<I", transport, 0x952e4)[0] != 0xf9403509 or
            struct.unpack_from("<I", transport, 0xa7794)[0] != 0xf9403d09):
        raise ValueError("Donor camera provider dispatch changed")
    return {
        "provider": slots["CameraProvider"],
        "stream": slots["CameraStream"],
        "donor_getProperties_slot": 0x68,
        "donor_prepareStream_slot": 0x78,
    }


SYSTEM_LIBS = (
    "libhidlbase.so",
    "libutils.so",
    "libcutils.so",
    "libc++.so",
    "libbase.so",
    "libfmq.so",
    "libcamera_metadata.so",
    "libandroid.so",
    "libnativewindow.so",
    "liblog.so",
    "android.hardware.camera.provider@2.4.so",
    "android.hardware.camera.device@3.2.so",
)


def compile_service(work: Path, sources: Sources) -> tuple[bytes, dict]:
    ndk.verify_local()
    tools = ndk.SDK / ndk.LLVM / "bin"
    includes = headers(sources, work)
    profile = calibration_profile(sources)
    header = factory_header(profile)
    (work / "vrx_camera_factory_data.h").write_bytes(header)
    for name in SYSTEM_LIBS:
        data = sources.read(PRO, "system", "/system/lib64/" + name)
        (work / name).write_bytes(data)
    transport = sources.read(PRO, "system_ext", "/lib64/" + TRANSPORT)
    (work / TRANSPORT).write_bytes(transport)
    binary_path = work / NAME
    args = [
        tools / "clang++.exe", "--target=aarch64-linux-android32", "-std=c++20",
        "-O2", "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++",
        "-nostdlib++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
        "-fPIE", "-pie",
        "-Wl,--no-undefined,-z,relro,-z,now,--pack-dyn-relocs=none",
        "-I", work, *includes, "-L.",
        SOURCE / "vrx_camera_signal.cpp",
        SOURCE / "vrx_camera_buffer.cpp",
        SOURCE / "vrx_camera_buffer_call.S",
        SOURCE / "vrx_camera_limits.cpp",
        SOURCE / "vrx_qvr_camera.cpp",
        SOURCE / "vrx_camera_provider.cpp",
        SOURCE / "vrx_camera_service.cpp",
        "-l:" + TRANSPORT,
        "-l:android.hardware.camera.provider@2.4.so",
        "-l:android.hardware.camera.device@3.2.so",
        "-lcamera_metadata", "-lhidlbase", "-lutils", "-lcutils", "-lbase",
        "-lfmq", "-l:libc++.so", "-llog", "-landroid", "-lnativewindow", "-ldl",
        "-o", binary_path,
    ]
    subprocess.run(
        args, cwd=work, check=True, timeout=300,
        env=dict(os.environ, TMP=str(work), TEMP=str(work), TMPDIR=str(work)))
    binary = binary_path.read_bytes()
    if (binary[:7] != b"\x7fELF\x02\x01\x01" or
            struct.unpack_from("<H", binary, 18)[0] != 183):
        raise ValueError("Camera service is not AArch64 PIE")
    dispatch = check_dispatch(tools, binary, transport, work)
    qvr = check_qvr_abi(sources)
    calibration = check_calibration_consumer(sources)
    report = {
        "binary": PROGRAM,
        "bytes": len(binary),
        "sha256": digest(binary),
        "v74_dispatch_slots": dispatch,
        "qvr_client": qvr,
        "calibration_consumer": calibration,
        "factory_header_sha256": digest(header),
        "camera_count": len(profile["lenses"]) + len(profile["color_lenses"]),
        "tracking_camera_count": len(profile["lenses"]),
        "color_camera_count": len(profile["color_lenses"]),
        "service_registered_verified": False,
        "calibration_verified_on_device": False,
        "streams_verified_on_device": False,
        "device_operations": [],
    }
    return binary, report


PROGRAM_META = b"u:object_r:vrx_camera_exec:s0\0"
QVR_META = b"u:object_r:vrx_camera_qvr_lib:s0\0"


def install(fs, sources: Sources, config: dict) -> dict:
    del config
    with tempfile.TemporaryDirectory(dir=fs.work, prefix="camera-") as temp:
        binary, report = compile_service(Path(temp), sources)
    program_attrs = attrs(fs.volume.inode_at("/bin/trackingservice"))
    rc_attrs = attrs(fs.volume.inode_at("/etc/init/trackingservice.rc"))
    fs.write(PROGRAM, binary, (*program_attrs[:3], PROGRAM_META))
    fs.write(RC, (SOURCE / "vrx-camera.rc").read_bytes(), rc_attrs)
    fs.mkdir(QVR_DIR, attrs(fs.volume.inode_at("/lib64"), directory=True))
    qvr = sources.read(BOARD, "vendor", "/lib64/" + QVR_NAME)
    if digest(qvr) != QVR_SHA256:
        raise ValueError("Unexpected QVR runtime client")
    fs.write(QVR_LIB, qvr, (0, 2000, 0o100644, QVR_META))
    report["qvr_runtime_library"] = {
        "path": "/system_ext" + QVR_LIB,
        "sha256": digest(qvr),
        "bytes": len(qvr),
    }
    return {"camera_service": report}


def inspect(fs, sources: Sources, config: dict, imports, stanzas: dict) -> dict:
    del config
    from vrx_services import SENSOR_MANIFEST, sensor_manifest

    binary = fs.read("", "system_ext", PROGRAM)
    qvr = fs.read("", "system_ext", QVR_LIB)
    if qvr != sources.read(BOARD, "vendor", "/lib64/" + QVR_NAME):
        raise ValueError("Camera QVR runtime client differs from S1154")
    row = stanzas.get(NAME)
    endpoint = PROVIDER + " default"
    from vrx_vintf import manifests

    providers = [
        h for m in manifests(fs, "vendor") for h in m.findall("hal")
        if h.findtext("name") == PROVIDER.split("@")[0] and
        (h.findall("interface[name='ICameraProvider']") or
         any("::ICameraProvider/" in (q.text or "") for q in h.findall("fqname")))
    ]
    if (not row or row["interfaces"] != [endpoint] or
            row["program"] != "/system_ext" + PROGRAM or
            row["user"] != ["system"] or row["class"] != ["hal"] or
            row["args"] or row["disabled"] or row["onrestart"] or
            not row.get("oneshot") or len(providers) != 1 or
            fs.read("", "system_ext", RC) != (SOURCE / "vrx-camera.rc").read_bytes() or
            fs.read("", "vendor", SENSOR_MANIFEST) != sensor_manifest(sources)):
        raise ValueError("Camera provider service declaration mismatch")
    if (attrs(fs.volume("", "system_ext").inode_at(PROGRAM)) !=
            (0, 2000, 0o100755, PROGRAM_META) or
            attrs(fs.volume("", "system_ext").inode_at(QVR_LIB)) !=
            (0, 2000, 0o100644, QVR_META)):
        raise ValueError("Invalid camera service file metadata")
    base = "/etc/selinux/system_ext_"
    for kind, rules in CONTEXTS.items():
        lines = fs.read("", "system_ext", base + kind + "_contexts").splitlines()
        for key, label in rules:
            expected = [key, b"u:object_r:" + label + b":s0"]
            if [line.split() for line in lines if line.split()[:1] == [key]] != [expected]:
                raise ValueError("Invalid camera context: " + key.decode())
    policy = fs.read("", "system_ext", base + "sepolicy.cil")
    if (SOURCE / "vrx_camera.cil").read_bytes() not in policy:
        raise ValueError("Camera SELinux policy missing or changed")
    dependencies = imports.inspect(binary, vendor=False)
    if (b"/system_ext/lib64/vrx_camera/libqvrcamera_client.qti.so\0" not in binary or
            dependencies["missing_libraries"] or dependencies["unresolved"] or
            dependencies["name_only"]):
        raise ValueError("Incomplete camera service runtime dependencies")
    qvr_dependencies = imports.inspect(qvr, vendor=False)
    imagebuffer = fs.read("", "system_ext", "/lib64/libimagebuffer.so")
    if imagebuffer != sources.read(PRO, "system_ext", "/lib64/libimagebuffer.so"):
        raise ValueError("Camera image buffer allocator changed")
    imagebuffer_dependencies = imports.inspect(imagebuffer, vendor=False)
    calibration = check_calibration_consumer(sources)
    for label, row in (("QVR client", qvr_dependencies),
                       ("ImageBuffer", imagebuffer_dependencies)):
        if row["missing_libraries"] or row["unresolved"] or row["name_only"]:
            raise ValueError(label + " runtime dependencies incomplete")
    return {
        "binary": "/system_ext" + PROGRAM,
        "sha256": digest(binary),
        "qvr_runtime_library": {
            "path": "/system_ext" + QVR_LIB,
            "sha256": digest(qvr),
        },
        "imports": dependencies,
        "qvr_imports": qvr_dependencies,
        "imagebuffer_imports": imagebuffer_dependencies,
        "calibration_consumer": calibration,
        "autostart": True,
        "provider_registered": False,
        "calibration_verified": False,
        "streams_verified": False,
    }
