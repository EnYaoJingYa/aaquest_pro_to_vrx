"""V237 IMU profile from the factory VIO rig, DSP axis order and native firmware."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from math import cos, fsum, hypot, isclose, isfinite, radians, sin
from pathlib import Path
from typing import Sequence
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from generate_v365_camera_head_pose_header import factory_central_pupil_frame, read_factory_head_calibration

FACTORY_CAMERA_SHA256 = "bb8aa96a892541990168866808c95fdd8aaa17930d2876501d6953283b6ada3f"
FACTORY_CONFIG_SHA256 = "32083a4105dbd6fd5fdb29aad997da9773c0756c7405b212085b2c822344cb29"
QVR_IMU_CONFIG = "/etc/qvr/cfg/356/1/65536/trinity.txt"
QVR_IMU_CONFIG_SHA256 = "8bec76be2778f38dc92c1553acac32b63f31f3607a86d39790167c7750ee90cf"
VRX_IMU_SENSOR_TYPE = "icm4x6xx"


def finite_vector(values: Sequence[float | str], length: int, name: str) -> tuple[float, ...]:
    """Reject missing/nonfinite physical parameters without supplying defaults."""
    result = tuple(float(value) for value in values)
    if len(result) != length or not all(isfinite(value) for value in result):
        raise ValueError(f"Invalid {name}")
    return result


Vector = tuple[float, float, float]
Matrix = tuple[Vector, Vector, Vector]


@dataclass(frozen=True)
class ImuCorrection:
    """Subtract the factory startup bias in QVR input axes, then left-multiply."""

    bias: Vector
    matrix: Matrix

    def apply(self, qvr_sample: Vector) -> Vector:
        sample = finite_vector(qvr_sample, 3, "QVR IMU sample")
        centered = tuple(x - b for x, b in zip(sample, self.bias, strict=True))
        return tuple(sum(x * y for x, y in zip(row, centered, strict=True)) for row in self.matrix)


@dataclass(frozen=True)
class FactoryImuPose:
    """Nominal CPF from the corrected VIO IMU frame; translation is the IMU origin in CPF."""

    rotation_xyzw: tuple[float, float, float, float]
    translation_m: Vector


@dataclass(frozen=True)
class VrxImuCalibration:
    """VRX inputs after the DSP axis mapping, outputs in native VIO correction axes."""

    source_xml_sha256: str
    accel: ImuCorrection
    gyro: ImuCorrection
    factory_tracking_config_sha256: str
    cpf_from_vio_imu: FactoryImuPose


def _rectification(scale: Vector, nonorthogonality: Vector) -> Matrix:
    # NavigationStates::init inverts U=[[1+k0,n0,n1],[0,1+k1,n2],[0,0,1+k2]].
    x, y, z = (1 + k for k in scale)
    xy, xz, yz = nonorthogonality
    if 0 in (x, y, z):
        raise ValueError("Singular VRX IMU factory scale")
    return (
        (1 / x, -xy / (x * y), (xy * yz - y * xz) / (x * y * z)),
        (0.0, 1 / y, -yz / (y * z)),
        (0.0, 0.0, 1 / z),
    )


def _rotation_vector_matrix(rotation_vector: Vector) -> Matrix:
    # The native loader uses a positive Rodrigues rotation for ombc and ombg.
    angle = hypot(*rotation_vector)
    sine = sin(angle) / angle if angle else 1.0
    cos_term = 2 * (sin(angle / 2) / angle) ** 2 if angle else 0.5
    x, y, z = rotation_vector
    return (
        (1 - cos_term * (y*y + z*z), cos_term * x*y - sine*z, cos_term * x*z + sine*y),
        (cos_term * y*x + sine*z, 1 - cos_term * (x*x + z*z), cos_term * y*z - sine*x),
        (cos_term * z*x - sine*y, cos_term * z*y + sine*x, 1 - cos_term * (x*x + y*y)),
    )


def _matrix_product(left: Matrix, right: Matrix) -> Matrix:
    columns = tuple(zip(*right, strict=True))
    # V237 was built with compensated float summation. Python 3.10's plain
    # sum changes the last digit of one serialized gyro coefficient.
    return tuple(tuple(fsum(x * y for x, y in zip(row, column, strict=True))
                       for column in columns) for row in left)


def verify_vio_imu_origin(xml: ElementTree.Element, config: dict) -> None:
    """Cross-check the factory IMU and VIO body origins through the actual left RGB lens."""
    state = xml.find("SFConfig/Stateinit")
    lenses = xml.findall("Camera[@cam_name='rgb-left']/Rig")
    if state is None or len(lenses) != 1:
        raise ValueError("Missing VRX factory IMU or left RGB reference")
    rig = lenses[0]
    values = finite_vector(rig.get("rowMajorRotationMat", "").split(), 9, "RGB-left rig rotation")
    rgb_from_tracking_a = (values[:3], values[3:6], values[6:])
    t_rgb_a = finite_vector(rig.get("translation", "").split(), 3, "RGB-left rig offset")
    body_from_a = _rotation_vector_matrix(finite_vector(state.get("ombc", "").split(), 3, "ombc"))
    t_body_a = finite_vector(state.get("tbc", "").split(), 3, "tbc")
    body_from_rgb = _matrix_product(body_from_a, tuple(zip(*rgb_from_tracking_a, strict=True)))
    t_body_rgb = tuple(origin - sum(x * y for x, y in zip(row, t_rgb_a, strict=True))
                       for origin, row in zip(t_body_a, body_from_rgb, strict=True))
    # In this file's optical convention the IMU coordinates are (-bodyY,-bodyX,-bodyZ).
    # Checking translation as well as all nine rotation entries exposes a wrong lens/origin.
    expected_rows = [tuple(-v for v in (*body_from_rgb[i], t_body_rgb[i])) for i in (1, 0, 2)]
    expected = (*expected_rows[0], *expected_rows[1], *expected_rows[2], 0, 0, 0, 1)
    actual = finite_vector(config["extrinsic"]["IMU2RGBMat4"], 16, "factory IMU/RGB transform")
    if any(abs(a - b) > 1e-7 for a, b in zip(actual, expected, strict=True)):
        raise ValueError("VRX IMU/RGB transform disagrees with the physical VIO rig")


def _factory_imu_pose(config: dict, xml: ElementTree.Element) -> FactoryImuPose:
    verify_vio_imu_origin(xml, config)
    factory_central_pupil_frame(config["frustum"])
    sensor = read_factory_head_calibration(config)
    # libmonado-service's Body_from_Head is Rx * Ry * Rz(z-90 degrees).
    # Its translation is Body_from_Head.rotation * sensorHeadOffset.
    x, y, z = sensor["sensorOrientationCorrect"]
    hx, hy, hz = (radians(angle) / 2 for angle in (x, y, z - 90))
    sx, sy, sz = sin(hx), sin(hy), sin(hz)
    cx, cy, cz = cos(hx), cos(hy), cos(hz)
    cpf_from_body = (-(sx*cy*cz + cx*sy*sz), -(cx*sy*cz - sx*cy*sz),
                     -(cx*cy*sz + sx*sy*cz), cx*cy*cz - sx*sy*sz)
    return FactoryImuPose(cpf_from_body, tuple(-v for v in sensor["sensorHeadOffset"]))


def read_vrx_imu_calibration(xml: bytes, config: dict) -> VrxImuCalibration:
    """Read a verified unit's startup coefficients without applying them to live samples."""
    digest = sha256(xml).hexdigest()
    if digest != FACTORY_CAMERA_SHA256:
        raise ValueError("VRX factory camera/IMU calibration differs from the reviewed unit")
    root = ElementTree.fromstring(xml)
    nodes = root.findall("SFConfig/Stateinit")
    if len(nodes) != 1:
        raise ValueError("Expected one native VIO initial state")

    def field(name: str) -> Vector:
        x, y, z = finite_vector(nodes[0].attrib.get(name, "").split(), 3, name)
        return x, y, z

    accel = _rectification(field("ka"), field("na"))
    gyro = _rectification(field("kg"), field("ng"))
    rotation = _rotation_vector_matrix(field("ombg"))
    # biasCorrectGyro multiplies R by the inverse scale/skew before applying it.
    gyro_in_vio = _matrix_product(rotation, gyro)
    return VrxImuCalibration(digest, ImuCorrection(field("aBias"), accel),
                             ImuCorrection(field("wBias"), gyro_in_vio), FACTORY_CONFIG_SHA256,
                             _factory_imu_pose(config, root))


def _device_from_imu(pose: FactoryImuPose) -> list[float]:
    x, y, z, w = finite_vector(pose.rotation_xyzw, 4, "CPF from IMU quaternion")
    if not isclose(x*x + y*y + z*z + w*w, 1.0, abs_tol=1e-8):
        raise ValueError("CPF from IMU quaternion must be unit length")
    tx, ty, tz = finite_vector(pose.translation_m, 3, "IMU origin in CPF")
    return [
        1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w), tx,
        2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w), ty,
        2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y), tz,
        0.0, 0.0, 0.0, 1.0,
    ]


def _axis_calibration(correction: ImuCorrection) -> dict:
    if len(correction.matrix) != 3:
        raise ValueError("IMU rectification must have three rows")
    matrix = [value for row in correction.matrix
              for value in finite_vector(row, 3, "IMU rectification row")]
    return {
        "Model": "Linear",
        "Offset": {"Model": "Constant", "ConstantOffset": finite_vector(correction.bias, 3, "IMU bias")},
        "RectificationMatrix": matrix,
    }


def encode_meta_imu_factory(calibration: VrxImuCalibration, *, device_serial: str,
                            source_unix_time: int, device_type: str, build_type: str,
                            build_subtype: str) -> str:
    """Encode field2 for uncorrected QVR-axis samples and a shared nominal CPF.

    Supply the physical device and build metadata from the same unit as the
    calibration. The source timestamp is UTC seconds from its factory record.
    """
    fields = (device_serial, device_type, build_type, build_subtype)
    if any(not isinstance(value, str) or not value.strip() or "\0" in value for value in fields):
        raise ValueError("Missing or invalid VRX factory identity")
    if type(source_unix_time) is not int or source_unix_time < 0:
        raise ValueError("Invalid factory calibration timestamp")
    timestamp = datetime.fromtimestamp(source_unix_time, timezone.utc)
    document = {
        "FileFormat": {"Version": "1", "Timestamp": timestamp.strftime("%Y-%m-%dT%H:%M:%S"),
                       "UnixTime": source_unix_time},
        "Device": {"DeviceType": device_type, "BuildType": build_type,
                   "BuildSubType": build_subtype, "SerialNumber": device_serial},
        "ImuCalibration": [{
            "Id": 0,
            "SensorType": VRX_IMU_SENSOR_TYPE,
            "DeviceFromImu": _device_from_imu(calibration.cpf_from_vio_imu),
            "Accelerometer": _axis_calibration(calibration.accel),
            "Gyroscope": _axis_calibration(calibration.gyro),
        }],
    }
    return json.dumps(document, separators=(",", ":"), allow_nan=False)


def compose_qvr_imu_axes(config: bytes) -> list[float]:
    """Compose Meta-from-QVR with the signed gather used by the 1154 DSP."""
    device_from_portrait = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    if sha256(config).hexdigest() != QVR_IMU_CONFIG_SHA256:
        raise ValueError("The installed vendor QVR sensor-axis configuration changed")
    lines = [line.split("#", 1)[0].partition("=") for line in config.decode("utf-8").splitlines()]
    entries = [value.split() for key, sep, value in lines if sep and key.strip() == "sensor_orientation"]
    if len(entries) != 1:
        raise ValueError("Expected one QVR sensor_orientation")
    axes = [int(value) for value in entries[0]]
    if sorted(abs(axis) for axis in axes) != [1, 2, 3]:
        raise ValueError("Invalid QVR sensor-axis permutation")
    # DSP 0xf0b4..0xf134 gathers portrait[j] = sign[j] * raw[index[j]].
    # Each output column here refers to the original Android direct-channel axes.
    result = [0.0] * 9
    for row in range(3):
        for j, axis in enumerate(axes):
            result[3 * row + abs(axis) - 1] = device_from_portrait[3 * row + j] * (1 if axis > 0 else -1)
    return result


def render(persist: Path, vendor: Path) -> bytes:
    """Generate the v3 profile using already hash-verified original images."""
    from ext4 import Volume

    with persist.open("rb") as image:
        volume = Volume(image)
        config = volume.inode_at("/slam/xr_device_config.json").open().read()
        if sha256(config).hexdigest() != FACTORY_CONFIG_SHA256:
            raise ValueError("Unexpected VRX factory configuration")
        native = json.loads(config)
        node = volume.inode_at("/slam/device_calibration.xml")
        timestamp = node.i_mtime
        calibration = read_vrx_imu_calibration(node.open().read(), native)
    with vendor.open("rb") as image:
        volume = Volume(image)
        rotation = compose_qvr_imu_axes(volume.inode_at(QVR_IMU_CONFIG).open().read())
        prop_lines = volume.inode_at("/build.prop").open().read().decode().splitlines()
    props = dict(line.split("=", 1) for line in prop_lines if "=" in line and not line.startswith("#"))
    if props.get("ro.vendor.build.fingerprint") != "Lenovo/kona:11/RKQ1.231213.001/1154:user/release-keys":
        raise ValueError("IMU calibration provenance does not match the reviewed hardware vendor build")
    factory = encode_meta_imu_factory(calibration, device_serial=native["serialNumber"],
        source_unix_time=timestamp, device_type=native["device"], build_type=props["ro.vendor.build.type"],
        build_subtype=props["ro.vendor.build.version.incremental"])
    x, y, z = rotation[:3], rotation[3:6], rotation[6:]
    if any(abs(sum(a * b for a, b in zip(row, other)) - (i == j)) > 1e-6
           for i, row in enumerate((x, y, z)) for j, other in enumerate((x, y, z)) if j <= i):
        raise ValueError("The IMU axes must be orthonormal")
    determinant = (x[0] * (y[1] * z[2] - y[2] * z[1])
                   + x[1] * (y[2] * z[0] - y[0] * z[2])
                   + x[2] * (y[0] * z[1] - y[1] * z[0]))
    if abs(determinant - 1.0) > 1e-6:
        raise ValueError("The IMU axis mapping must be a proper rotation")
    # V237 explicitly uses raw DSP samples and a 1.5-period pairing window.
    gap_ns = 1_464_844
    quoted_factory = factory.replace("\\", "\\\\").replace('"', '\\"')
    return (
        f"vrx1154-v74-imu 3\n977 1024000 {gap_ns} raw\n"
        + " ".join(str(value) for value in rotation) + "\n"
        + f'"{VRX_IMU_SENSOR_TYPE}"\n"{quoted_factory}"\n""\n'
    ).encode("utf-8")
