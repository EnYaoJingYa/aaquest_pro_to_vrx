"""Read the local six-camera rig. Only non-identifying checks go to reports."""
from __future__ import annotations

import json
import math
import struct
import xml.etree.ElementTree as ET

from ext4 import Volume
from vrx_sources import Sources, factory

NAMES = ("trackingA", "trackingB", "ctrl-trackingA", "ctrl-trackingB", "rgb-left", "rgb-right")
# Row-major 3x4 rigid maps, column vectors. Camera optical axes to graphics axes.
FLIP = (1, 0, 0, 0, 0, -1, 0, 0, 0, 0, -1, 0)
BODY = (0, -1, 0, 0, -1, 0, 0, 0, 0, 0, -1, 0)
IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0)


def vector(values, length):
    numbers = tuple(map(float, values.split() if isinstance(values, str) else values))
    if len(numbers) != length or not all(map(math.isfinite, numbers)):
        raise ValueError("Invalid VRX factory vector")
    return numbers


def compose(a, b):
    return tuple(sum(a[4*i+k] * b[4*k+j] for k in range(3)) + (a[4*i+3] if j == 3 else 0)
                 for i in range(3) for j in range(4))


def inverse(m):
    return tuple(m[j*4+i] if j < 3 else -sum(m[k*4+i] * m[k*4+3] for k in range(3))
                 for i in range(3) for j in range(4))


def error(a, b):
    return max(abs(x-y) for x, y in zip(a, b, strict=True))


def rigid(m):
    if len(m) == 16:
        if m[12:] != (0, 0, 0, 1):
            raise ValueError("Invalid homogeneous matrix")
        m = m[:12]
    a, b, c, _, d, e, f, _, g, h, i, _ = m
    det = a*(e*i-f*h) - b*(d*i-f*g) + c*(d*h-e*g)
    if abs(det-1) > 1e-6 or error(compose(m, inverse(m)), IDENTITY) > 1e-6:
        raise ValueError("Non-rigid factory transform")
    return m


def from_state(state):
    """Rodrigues rotation and translation from trackingA to the inertial body."""
    return from_axis_angle(vector(state["ombc"], 3), vector(state["tbc"], 3))


def from_axis_angle(axis, t):
    """Return a row-major rigid matrix for a rotation vector in radians."""
    x, y, z = axis
    angle = math.hypot(*axis)
    if not angle:
        return (1, 0, 0, t[0], 0, 1, 0, t[1], 0, 0, 1, t[2])
    skew = (0, -z, y, z, 0, -x, -y, x, 0)
    s = math.sin(angle) / angle
    q = 2 * (math.sin(angle/2) / angle)**2
    return rigid(tuple(t[i] if j == 3 else (math.cos(angle) if i == j else 0)
                       + s*skew[3*i+j] + q*axis[i]*axis[j] for i in range(3) for j in range(4)))


def optical_roles(records: list, catalog: list) -> dict:
    """Derive optical roles in display coordinates. Never infer stream order from array indices."""
    pairs = {}
    for entry, record in zip(catalog, records, strict=True):
        m = record["display_from_optical"]
        # The third column is the optical +Z direction. Forward in display
        # graphics coordinates is -Z, up +Y, and right +X.
        x, y, z = m[2], m[6], m[10]
        if z >= 0 or not m[3]:
            raise ValueError("Camera does not face the external scene or has ambiguous side")
        side = "left" if m[3] < 0 else "right"
        pair = pairs.setdefault(entry["group"], {})
        if side in pair:
            raise ValueError("Stereo cameras on the same side of the display")
        pair[side] = (entry["name"], abs(math.atan2(x, -z)))
        entry.update(optical_side=side, optical_pitch="up" if y > 0 else "down" if y < 0 else "level")
    gray = ("tracking", "ctrl-tracking")
    if any(set(pairs[group]) != {"left", "right"} for group in (*gray, "rgb")):
        raise ValueError("Incomplete optical calibration")
    # Pick the smallest horizontal divergence on both sides. This is only
    # a candidate for MR until measured stereo overlap and pixel order agree.
    first, second = gray
    delta = [pairs[first][side][1] - pairs[second][side][1] for side in ("left", "right")]
    group = first if max(delta) < 0 else second if min(delta) > 0 else None
    return {"gray_pair_by_minimum_yaw": group,
            "optical_pairs": {g: {key: value[0] for key, value in pair.items()} for g, pair in pairs.items()},
            "overlap_verified": False, "active_camera_assignment": None}


def read_rig(sources: Sources, profile: dict):
    """Verify both reference paths in memory. Physical stream order is still unmeasured."""
    with sources.source(factory.PERSIST).open("rb") as stream:
        volume = Volume(stream)
        with volume.inode_at("/slam/device_calibration.xml").open() as xml:
            root = ET.fromstring(xml.read())
        with volume.inode_at("/slam/xr_device_config.json").open() as data:
            device = json.loads(data.read(), object_pairs_hook=factory.unique_fields)
    if not root.get("deviceUID") or root.get("deviceUID") != device["serialNumber"]:
        raise ValueError("Inconsistent headset calibration identity")
    cameras = root.findall("Camera")
    if tuple(c.get("cam_name") for c in cameras) != NAMES:
        raise ValueError("Unexpected camera calibration order")
    records, catalog = [], []
    for index, camera in enumerate(cameras):
        group = ("tracking", "ctrl-tracking", "rgb")[index//2]
        rgb = group == "rgb"
        info = profile["rgb_channels"][NAMES[index]] if rgb else profile["streams"][group]
        width, height = map(int, info["res"].split()[:2])
        optical = camera.find("Calibration").attrib
        w, h = map(int, optical["size"].split())
        if (camera.get("id") != str(index) or camera.get("name") != NAMES[index]
                or (w if rgb else w*2, h) != (width, height) or optical["model"] != "FISHEYE_4_PARAMETERS"):
            raise ValueError("Calibration and stereo profile disagree")
        radial = vector(optical["radial_distortion"], 6)
        focal = vector(optical["focal_length"], 2)
        center = vector(optical["principal_point"], 2)
        if any(radial[4:]) or min(focal) <= 0 or not (0 <= center[0] < w and 0 <= center[1] < h):
            raise ValueError("Invalid fisheye parameters")
        rig = camera.find("Rig").attrib
        r = vector(rig["rowMajorRotationMat"], 9)
        t = vector(rig["translation"], 3)
        transform = rigid(tuple(t[i] if j == 3 else r[i*3+j] for i in range(3) for j in range(4)))
        shutter = camera.find("RollingShutter")
        line = 0.0 if shutter is None else vector(shutter.get("linetime"), 1)[0]
        if ((group == "rgb") != (shutter is not None)
                or shutter is not None and (line <= 0 or shutter.get("isRollingShutter") != "true")):
            raise ValueError("Unexpected rolling shutter declaration")
        delay, = vector(camera.find("TimeAlignment").get("delta"), 1)
        records.append({"optical_from_reference": transform, "focal": focal, "center": center,
                        "radial": radial[:4], "line_time_raw": line, "alignment_raw": delay})
        catalog.append({"calibration_index": index, "name": NAMES[index], "group": group,
                        "declared_driver_ids": info["id"], "native_size": [w, h],
                        "rolling_shutter": shutter is not None, "capture_details": camera.find("CaptureDetails") is not None,
                        "verified_stream_half": None, "quest_camera_id": None})
    if error(records[0]["optical_from_reference"], IDENTITY) > 1e-8:
        raise ValueError("Unexpected reference camera")
    imu = compose(BODY, from_state(root.find("SFConfig/Stateinit").attrib))
    ext = device["extrinsic"]
    a, b, c = (rigid(vector(ext[key], 16)) for key in ("IMU2RGBMat4", "RGB2DisplayMat4", "IMU2DisplayMat4"))
    left = records[4]["optical_from_reference"]
    imu_error = error(compose(imu, inverse(left)), a)
    display_error = error(compose(FLIP, compose(a, compose(b, FLIP))), c)
    if max(imu_error, display_error, error(c[3::4], vector(ext["IMU2DisplayHeadOffset"], 3))) > 1e-7:
        raise ValueError("Factory IMU, RGB and display coordinate frames disagree")
    for record in records:
        camera = record["optical_from_reference"]
        # Reference result through RGB-left. The native path goes through the IMU.
        record["display_from_optical"] = compose(FLIP, compose(inverse(b), compose(left, inverse(camera))))
        record["native_input"] = struct.pack("<36d", *imu, *c, *camera)
    roles = optical_roles(records, catalog)
    summary = {"camera_groups": catalog, "optical_roles": roles, "imu_rgb_residual_max": imu_error,
               "display_residual_max": display_error, "xr_config_resolution": device["display"]["resolution"],
               "sensor_profile_proximity": bool(device["sensor"]["sensorEnableProximity"]),
               "axes_verified_on_device": False, "exposure_delay_applied": False,
               "physical_stream_order_verified": False, "eye_projection_verified": False}
    return records, summary
