"""Check registration and replay S1154 samples against installed OpenXR action frames."""
import argparse
import hashlib
import io
import json
import math
from pathlib import Path
from xml.etree import ElementTree
import re
import struct
import sys
from zipfile import ZipFile

# The service rounds four 3D positions to millimetres. Each can contribute
# at most sqrt(3)*0.5 mm to the difference of the two distances.
ROUNDING_MM = 2 * math.sqrt(3) + 0.01
ROOT = Path(__file__).resolve().parents[1]
CLIENT = "/priv-app/VrDriver/lib/arm64/libvrapiimpl.so"


def installed_frames(client):
    """Independently decode the six v74 action arguments from the packaged client."""
    # The HMD-specific JEDI branch must preserve the last-seen ID and
    # reach Hollywood's original mov w0, #6000, then asset row 2.
    if (client[0x3c2684:0x3c2688].hex() != "c0030035"
            or client[0x3c26f4:0x3c26fc].hex() != "02feff54e0031f2a"
            or client[0x3c26b4:0x3c26bc].hex() != "00ee825211000014"
            or client[0x2b10cc:0x2b10e4].hex() != "e8ed82120800080b1fa10f71a20000544000805214000014"):
        raise ValueError("Unexpected VRX controller model selection")
    table, = struct.unpack_from("<Q", client, 32)
    kind, flags, offset, address, _, size, memory, align = struct.unpack_from(
        "<II6Q", client, table + 4 * 56)
    if (kind, flags, offset, align) != (1, 5, table, 4096) or not (
            size == memory == len(client) - offset and 56 <= size <= align):
        raise ValueError("Missing VRX OpenXR profile segment")
    if client[0x4bb414:0x4bb424].hex() != "80c0c03c8100c03d80c2813c8106803d":
        raise ValueError("Unexpected v74 pose copy from x4")
    sys.path.insert(0, str(ROOT / "src/system_ext/config"))
    try:
        from vrx_controller_geometry import controller_frames
    finally:
        sys.path.pop(0)
    expected = controller_frames()
    result = {}
    for name, reg, grip, aim in (
        ("touch", 4, (0x4c5540, 0x4c5558), (0x4c55bc, 0x4c55d8)),
        ("touch_plus", 21, (0x4c67ec, 0x4c680c), (0x4c6870, 0x4c6894)),
        ("touch_pro", 23, (0x4c7cf4, 0x4c7d14), (0x4c7d78, 0x4c7d9c)),
    ):
        for role, field, (pc, call) in (("grip", 16, grip), ("aim", 2, aim)):
            page, add = struct.unpack_from("<II", client, pc)
            if page & 0x9f00001f != 0x90000000 | reg or add & 0xffc003ff != 0x91000000 | reg << 5 | reg:
                raise ValueError(f"Bad {name} {role} selector")
            delta = ((page >> 5 & 0x7ffff) << 2) | (page >> 29 & 3)
            dest = (pc & ~4095) + (((delta ^ 0x100000) - 0x100000) << 12) + (add >> 10 & 4095)
            if not address <= dest <= address + size - 28:
                raise ValueError(f"Unmapped {name} {role} pose")
            args = [w for w, in struct.iter_unpack("<I", client[pc+8:call+4])]
            if (args[-1] != 0x94000000 | (((0x4bb398 - call) // 4) & 0x3ffffff)
                    or (0x52800002 | field << 5) not in args
                    or (reg != 4 and (0xaa0003e4 | reg << 16) not in args)):
                raise ValueError(f"Bad v74 action call for {name} {role}")
            start = offset + dest - address
            if client[start:start+28] != struct.pack("<7f", *expected[role]):
                raise ValueError(f"S1154 frame mismatch for {name} {role}")
            result[role] = struct.unpack_from("<7f", client, start)
    return result


def client_from_image(path):
    sys.path.insert(0, str(ROOT / "toolchain/local/python-ext4"))
    try:
        from ext4 import Volume
    finally:
        sys.path.pop(0)
    with path.open("rb") as stream:
        apex = Volume(stream).inode_at("/apex/com.meta.xr.apex").open().read()
    with ZipFile(io.BytesIO(apex)) as archive:
        info = archive.getinfo("apex_payload.img")
        if info.file_size != 69 * 1024 * 1024:
            raise ValueError("Unexpected XR APEX payload")
        payload = Volume(io.BufferedReader(io.BytesIO(archive.read(info))))
        return payload.inode_at(CLIENT).open().read()


def frames_from_image(path):
    return installed_frames(client_from_image(path))


def _multiply(q, r):
    x, y, z, w = q
    a, b, c, d = r
    return (w*a + x*d + y*c - z*b, w*b + y*d + z*a - x*c,
            w*c + z*d + x*b - y*a, w*d - x*a - y*b - z*c)


def _vector(value, size):
    v = tuple(map(float, value.split(",")))
    if len(v) != size or not all(map(math.isfinite, v)):
        raise ValueError("Invalid controller sample")
    if size == 3:
        return v
    length = math.hypot(*v)
    if abs(length - 1) > .001:
        raise ValueError("Non-unit controller rotation")
    return tuple(x / length for x in v)


def replay_frames(lines, frames, required_hand=None):
    """Compare the runtime's local transform with a same-target OEM prediction."""
    records = {}
    for line in lines:
        match = re.search(r"VrxCompat (local_q|local) hand=([01]) target=(\d+) ", line)
        if not match:
            continue
        key = int(match[2]), int(match[3])
        row = records.setdefault(key, {})
        if match[1] in row:
            raise ValueError("Repeated local pose at one target")
        row[match[1]] = dict(re.findall(r"(\w+)=([^\s]+)", line))
    counts, unpaired = [0, 0], [0, 0]
    peaks = {k: {"mm": 0., "degrees": 0.} for k in ("grip", "aim")}
    for (hand, target), row in records.items():
        if len(row) != 2 or target <= 0:
            unpaired[hand] += 1
            continue
        p, q = row["local"], row["local_q"]
        body = _vector(p["body"], 3)
        rot = _vector(q["body"], 4)
        inverse = (-rot[0], -rot[1], -rot[2], rot[3])
        counts[hand] += 1
        for role, peak in peaks.items():
            frame = frames[role]
            delta = _multiply(_multiply(rot, (*frame[4:], 0.)), inverse)
            predicted = [a+b for a, b in zip(body, delta)]
            error = math.dist(predicted, _vector(p[role], 3))
            dq = _multiply(rot, frame[:4])
            dot = sum(x*y for x, y in zip(dq, _vector(q[role], 4))) / math.hypot(*dq)
            angle = math.degrees(2 * math.acos(min(1., abs(dot))))
            peak["mm"] = max(peak["mm"], 1000 * error)
            peak["degrees"] = max(peak["degrees"], angle)
    hands = [required_hand] if required_hand is not None else [0, 1]
    # Four-decimal logs round both endpoints and both unit quaternions.
    ok = all(counts[h] and not unpaired[h] for h in hands) and all(
        p["mm"] <= .18 and p["degrees"] <= .024 for p in peaks.values())
    return {"passed": ok, "pairs": counts, "unpaired": unpaired, "maximum_error": peaks,
            "physical_alignment_verified": False}


def stationary_pair_motion(rows, rings):
    """Separate motion of the midpoint from changes in the distance between rings."""
    sys.path.insert(0, str(ROOT / "src/system_ext/config"))
    try:
        import controller_ring as geom
        from vrx_controller_geometry import controller_frames
    finally:
        sys.path.pop(0)
    frames = controller_frames()
    grip, aim = frames["grip"], frames["aim"]
    if aim[:4] != (0., 0., 0., 1.):
        raise ValueError("Cannot infer the body Z axis from a rotated aim frame")
    # The fitted center is in grip axes. Express its displacement from
    # the logged ray origin in the S1154 controller's local axes.
    offsets = [geom.sub(geom.add(grip[4:], geom.rotate(grip[:4], geom.reference(ring).center)),
                        aim[4:]) for ring in rings]
    samples = ({}, {})
    for (hand, target), row in sorted(rows.items()):
        c, ray = row.get("contact"), row.get("floor_ray")
        if not c or not ray or "origin" not in ray or "dir" not in ray:
            continue
        capture = int(c["capture"])
        if capture <= 0 or capture != int(ray["capture"]):
            raise ValueError("Invalid ring observation time")
        # R^T * worldUp and R * localZ constrain the rotation except when
        # the ray is vertical. Do not invent a yaw for that case.
        up = geom.unit(_vector(c["up"], 3))
        z = geom.mul(geom.unit(_vector(ray["dir"], 3)), -1.)
        if abs(up[2] - z[1]) > 2e-5:
            raise ValueError("Inconsistent controller up and aim axes")
        if math.hypot(*up[:2]) < .05:
            continue
        u = geom.unit(geom.sub((0., 1., 0.), geom.mul(z, z[1])))
        v = geom.cross(z, u)
        a, b = geom.unit(up[:2])
        x = geom.sub(geom.mul(u, a), geom.mul(v, b))
        y = geom.add(geom.mul(u, b), geom.mul(v, a))
        origin = _vector(ray["origin"], 3)
        if abs(origin[1] - geom.dot(aim[4:], up) - float(c["body_y"])) > .00002:
            raise ValueError("Ray origin and controller height disagree")
        center = geom.add(origin, tuple(geom.dot(axis, offsets[hand]) for axis in zip(x, y, z)))
        samples[hand].setdefault((c["ref"], capture), []).append((target, center))

    pairs = []
    for key in sorted(samples[0].keys() & samples[1].keys()):
        # One pair per optical observation even when a prediction was
        # submitted repeatedly. Never pair across epochs or references.
        skew, p, q = min((abs(t0 - t1), p, q) for t0, p in samples[0][key]
                         for t1, q in samples[1][key])
        pairs.append((skew, math.dist(p, q), geom.mul(geom.add(p, q), .5)))
    if len(pairs) < 2:
        return None
    skew, separation, mid = zip(*pairs)
    return {"shared_captures": len(pairs), "maximum_target_skew_ms": round(max(skew) / 1e6, 3),
            "center_distance_range_mm": [round(1000 * f(separation), 2) for f in (min, max)],
            "midpoint_last_minus_first_mm": [round(1000 * x, 2) for x in geom.sub(mid[-1], mid[0])]}


def stationary_drift(lines, first, last, required_hand=None):
    """Measure changes, not absolute heights, in a confirmed hands-at-rest interval."""
    if not 0 < first < last:
        raise ValueError("Expected an increasing range of monotonic target timestamps")
    sys.path.insert(0, str(ROOT / "src/system_ext/config"))
    try:
        from vrx_controller_geometry import SCTRL_CONFIG, ring_vertices
        rings = ring_vertices(SCTRL_CONFIG.read_bytes())
    finally:
        sys.path.pop(0)
    rows = {}
    for line in lines:
        match = re.search(r"VrxCompat (prediction|local_q|local|contact|floor_ray|displacement) hand=([01]) target=(\d+) ", line)
        if not match or not first <= int(match[3]) <= last:
            continue
        key = int(match[2]), int(match[3])
        row = rows.setdefault(key, {})
        if match[1] in row:
            raise ValueError("Duplicate diagnostic record at one target")
        row[match[1]] = dict(re.findall(r"(\w+)=([^\s]+)", line))

    def dot(a, b):
        return sum(x*y for x, y in zip(a, b))

    result = {}
    for hand in ([required_hand] if required_hand is not None else [0, 1]):
        heights, generations, predictions = [], set(), []
        motion, anchors = [], set()
        corrected = []
        direct = 0
        for (index, target), row in sorted(rows.items()):
            if index != hand or "contact" not in row or "floor_ray" not in row:
                continue
            c, ray = row["contact"], row["floor_ray"]
            generations.add((c["ref"], ray["epoch"]))
            if c["capture"] != ray["capture"]:
                raise ValueError("Mismatched contact and ray captures")
            up, qvr = _vector(c["up"], 3), _vector(c["qvr_up"], 3)
            if any(abs(math.hypot(*u)-1) > 1e-4 for u in (up, qvr)):
                raise ValueError("Non-unit up axis")
            head, body = float(c["head_y"]), float(c["body_y"])
            if "source_y" in c:
                source = float(c["source_y"])
                published = float(c.get("published_y", c["source_y"]))
                if "shift" in c or "published_y" in c:
                    if "shift" not in c or "published_y" not in c:
                        raise ValueError("Incomplete SCTRL publication record")
                    shift = _vector(c["shift"], 3)
                    if (not math.isfinite(published) or not 0 < math.hypot(*shift) < .1 or
                            abs(published - shift[1] - source) > .000007):
                        raise ValueError("SCTRL translation not removed exactly once")
                    corrected.append((published, source, math.hypot(*shift)))
                direct += 1
                if "prediction" in row:
                    pre = row["prediction"]
                    raw = float(pre["raw_y"])
                    delta = _vector(pre["delta"], 3)
                    if (pre["capture"] != c["capture"] or not math.isfinite(raw)
                            or abs(raw + delta[1] - published) > .00002):
                        raise ValueError("Prediction does not match the recorded controller capture")
                    predictions.append((raw, published, *delta))
            elif "local" in row and "local_q" in row:
                # Older builds reported only head-relative position. Rotate
                # it back into body axes to project onto each world's up.
                if c["capture"] != row["local_q"]["capture"]:
                    raise ValueError("Mismatched local capture")
                q = _vector(row["local_q"]["body"], 4)
                p = _vector(row["local"]["body"], 3)
                inv = (-q[0], -q[1], -q[2], q[3])
                offset = _multiply(_multiply(inv, (*p, 0.)), q)[:3]
                if abs(head + dot(up, offset) - body) > .001:
                    raise ValueError("Inconsistent local and world positions")
                source = head - float(ray["dy"]) + dot(qvr, offset)
            else:
                continue
            original = source + min(dot(qvr, v) for v in rings[hand])
            mapped = body + min(dot(up, v) for v in rings[hand])
            if not all(map(math.isfinite, (original, mapped, head))):
                raise ValueError("Invalid stationary heights")
            heights.append((target, int(c["capture"]), head, original, mapped, mapped-original))
            if "displacement" in row:
                change = row["displacement"]
                anchor = int(change["anchor"])
                if not 0 < anchor <= target or change["capture"] != c["capture"]:
                    raise ValueError("Mismatched controller displacement sample")
                anchors.add(anchor)
                h, src, dst = (_vector(change[k], 3) for k in ("head", "source", "mapped"))
                motion.append((h, src, dst, tuple(y - x for x, y in zip(src, dst))))
        if len(generations) != 1 or len(heights) < 2 or heights[-1][1] <= heights[0][1]:
            raise ValueError(f"Need distinct captures in one reference and epoch for hand {hand}")
        if corrected and (len(corrected) != direct or
                          max(v[2] for v in corrected) - min(v[2] for v in corrected) > .000002):
            raise ValueError("Mixed or inconsistent SCTRL publication transforms")
        names = ("head", "lenovo_ring", "quest_ring", "registration_contribution")
        if len(anchors) > 1:
            raise ValueError("Controller acquisition changed during stationary interval")
        stages = ("head", "corrected_body", "registered_body", "registration_contribution")
        displacement = None
        spans = None
        if len(motion) >= 2:
            displacement = {
                name: [round(1000 * (end - start), 2) for start, end in zip(a, b)]
                for name, a, b in zip(stages, motion[0], motion[-1])
            }
            # A head sweep can return to its starting point. Take the range
            # of the paired residuals, never the difference of two ranges.
            spans = {
                name: [round(1000 * (max(axis) - min(axis)), 3) for axis in zip(*samples)]
                for name, samples in zip(stages, zip(*motion))
            }
        result[("left", "right")[hand]] = {
            "displacement_samples": len(motion),
            "body_xyz_span_mm": spans,
            "body_xyz_last_minus_first_mm": displacement,
            "pairs": len(heights), "direct_source_heights": direct,
            "publication_inverse_samples": len(corrected),
            "published_vs_corrected_drift_y_mm": (
                {stage: round(1000 * (corrected[-1][i] - corrected[0][i]), 2)
                 for i, stage in enumerate(("published", "corrected"))}
                if len(corrected) >= 2 else None),
            "same_capture_predictions": len(predictions),
            "prediction_delta_peak_abs_mm": (
                [round(1000 * max(map(abs, axis)), 2) for axis in list(zip(*predictions))[2:]]
                if predictions else None),
            "body_y_last_minus_first_mm": (
                {stage: round(1000 * (predictions[-1][i] - predictions[0][i]), 2)
                 for i, stage in enumerate(("before_prediction", "after_prediction"))}
                if len(predictions) >= 2 else None),
            "targets_ns": [heights[0][0], heights[-1][0]],
            "last_minus_first_mm": {key: round(1000 * (heights[-1][i] - heights[0][i]), 2)
                                    for i, key in enumerate(names, 2)},
            "span_mm": {key: round(1000 * (max(col)-min(col)), 2)
                        for key, col in zip(names, list(zip(*heights))[2:])},
        }
    if required_hand is None:
        result["pair_motion"] = stationary_pair_motion(rows, rings)
    return result


def factory_tracking_rig():
    """Use a single physical rig for projection and independent stereo measurements."""
    previous = sys.path[:]
    try:
        sys.path[:0] = [str(ROOT / p) for p in ("toolchain/local/python-ext4",
                        "src/system_ext/native_services", "src/system_ext/config")]
        from ext4 import Volume
        import imu_profile
        from controller_ring import add, sub, dot, rotate
        from vrx_controller_geometry import SCTRL_CONFIG, body_markers
    finally:
        sys.path[:] = previous
    with (ROOT / "inputs/device/vrx_1154/vrx_persist.img").open("rb") as stream:
        volume = Volume(stream)
        config = volume.inode_at("/slam/xr_device_config.json").open().read()
        xml = volume.inode_at("/slam/device_calibration.xml").open().read()
    if hashlib.sha256(config).hexdigest() != imu_profile.FACTORY_CONFIG_SHA256:
        raise ValueError("Unexpected S1154 rig configuration")
    imu = imu_profile.read_vrx_imu_calibration(xml, json.loads(config)).cpf_from_vio_imu
    x, y, z, w = imu.rotation_xyzw
    imu_from_head = (-x, -y, -z, w)
    rig = ElementTree.fromstring(xml)
    state = rig.find("SFConfig/Stateinit")
    markers = body_markers(SCTRL_CONFIG.read_bytes())

    def values(node, key):
        return tuple(map(float, node.attrib[key].split()))

    a_from_imu = tuple(zip(*imu_profile._rotation_vector_matrix(values(state, "ombc"))))
    a_origin = values(state, "tbc")
    lenses = {}
    for name in ("trackingA", "trackingB", "ctrl-trackingA", "ctrl-trackingB"):
        lens = rig.find(f"Camera[@cam_name='{name}']")
        extrinsic, optics = lens.find("Rig"), lens.find("Calibration")
        if optics.get("model") != "FISHEYE_4_PARAMETERS":
            raise ValueError("Unexpected tracking camera model")
        rows = values(extrinsic, "rowMajorRotationMat")
        lenses[name] = (tuple(rows[i:i+3] for i in (0, 3, 6)), values(extrinsic, "translation"),
                        math.atan(float(optics.get("distortion_limit"))),
                        values(optics, "radial_distortion")[:4], values(optics, "size"),
                        values(optics, "focal_length"), values(optics, "principal_point"))

    def apply(rows, v):
        return tuple(dot(row, v) for row in rows)

    def ray(name, pixel):
        # Invert the same four-coefficient fisheye law, then undo Rig, Stateinit
        # and CPF-from-IMU in reverse order. Positions are metres, +Y up, -Z forward.
        rotation, offset, limit, coeff, size, focal, center = lenses[name]
        if not all(0 <= n < end for n, end in zip(pixel, size, strict=True)):
            return None
        x, y = ((n-c)/f for n, c, f in zip(pixel, center, focal, strict=True))
        r = math.hypot(x, y)
        def radius(t):
            return t + sum(k * t**(3+2*i) for i, k in enumerate(coeff))
        if r > radius(limit):
            return None
        lo, hi = 0., limit
        for _ in range(30):
            mid = (lo+hi)/2
            if radius(mid) < r:
                lo = mid
            else:
                hi = mid
        scale = math.sin(lo)/r if r else 0.
        def direction(v):
            v = apply(zip(*rotation), v)
            return rotate(imu.rotation_xyzw, apply(zip(*a_from_imu), v))
        origin = add(imu.translation_m, rotate(imu.rotation_xyzw, a_origin))
        return sub(origin, direction(offset)), direction((scale*x, scale*y, math.cos(lo)))

    def project(hand, body, q):
        points = []
        for p, normal in markers[hand]:
            head = add(body, rotate(q, p))
            point = rotate(imu_from_head, sub(head, imu.translation_m))
            direction = rotate(imu_from_head, rotate(q, normal))
            points.append((apply(a_from_imu, sub(point, a_origin)), apply(a_from_imu, direction)))
        counts = {}
        for name, (rotation, offset, limit, coeff, size, focal, center) in lenses.items():
            inside = facing = 0
            for point, normal in points:
                position = add(apply(rotation, point), offset)
                x, y, z = position
                rho = math.hypot(x, y)
                theta = math.atan2(rho, z)
                if z <= 0 or theta > limit:
                    continue
                radius = theta + sum(k * theta**(3+2*i) for i, k in enumerate(coeff))
                scale = radius / rho if rho else 0
                if all(0 <= c + f * v * scale < bound
                       for c, f, v, bound in zip(center, focal, (x, y), size, strict=True)):
                    inside += 1
                    facing += int(dot(position, apply(rotation, normal)) < 0)
            counts[name] = {"in_frame": inside, "facing_lens": facing}
        return counts
    return project, ray, markers


def factory_led_projector():
    """Project a head-relative body into the four grey cameras. No occlusion or intensity data."""
    return factory_tracking_rig()[0]


class PredictionClock:
    """Compare time differences. SCTRL uses BOOTTIME and the gateway uses MONOTONIC."""
    def __init__(self):
        self.latest = {}
        self.pending = {}
        self.requests = [0, 0]
        self.pairs = [0, 0]
        self.peak_us = [None, None]
        self.errors = []

    def read(self, number, line):
        if not any(tag in line for tag in ("predict_dt", "VrxCompat request ", "VrxCompat prediction ")):
            return
        # A gateway can be sharing logcat with other clients. Only associate
        # a native call and its result on the same thread in epoch-format logs.
        match = re.match(r"^\s*\d+\.\d+\s+(\d+)\s+(\d+)\s+[VDI]\s+(\w+)\s*:\s*(.*)", line)
        if not match:
            return
        pid, tid, tag, msg = match.groups()
        key = pid, tid
        if tag == "SCTRL_CLIENT":
            row = re.fullmatch(r"predict_dt([01]): (.*)", msg.strip())
            if row:
                self.latest.pop(key, None)
                values = re.split(r"[,;]\s*", row[2])
                if len(values) == 6:
                    try:
                        age, requested, effective = map(float, values[3:])
                    except ValueError:
                        return
                    if all(map(math.isfinite, (age, requested, effective))):
                        self.latest[key] = (1-int(row[1]), age, effective-requested)
            return
        if tag != "VrxCompat":
            return
        row = re.match(r"VrxCompat (request|prediction) hand=([01]) target=(\d+) (query|capture)=(\d+)", msg)
        if not row:
            return
        hand, target, stamp = int(row[2]), int(row[3]), int(row[5])
        if row[1] == "request":
            self.requests[hand] += 1
            self.pending.pop(key, None)
            native = self.latest.pop(key, None)
            if row[4] != "query" or stamp-target not in (11_000_000, 22_000_000):
                self.errors.append([number, "invalid_prediction_request"])
            elif native and native[0] == hand:
                self.pending[key] = (hand, target, native[1], native[2])
            return
        pair = self.pending.pop(key, None)
        if not pair or pair[:2] != (hand, target) or row[4] != "capture":
            return
        # The Java log requires the exact same ring entry before and after
        # prediction. S1154 logs print six decimal seconds.
        # d3 = requested - capture, d5 - d4 = effective - requested.
        error_us = abs((pair[2] + pair[3])*1e6 - (target-stamp)/1e3)
        self.pairs[hand] += 1
        self.peak_us[hand] = max(self.peak_us[hand] or 0, round(error_us, 3))
        # Allow the gateway's 50 us sensor clock bracket plus log rounding.
        if error_us > 53:
            self.errors.append([number, "sctrl_time_differs_from_target"])

    def summary(self):
        return {"requests_by_hand": self.requests, "matched_by_hand": self.pairs,
                "max_time_error_us": self.peak_us, "errors": self.errors[:10],
                "error_count": len(self.errors)}


class TrackingTrace:
    """Correlate each dropout with upstream events, never infer a missing frame from log loss."""
    def __init__(self):
        self.previous = None
        self.last_state = {}
        self.gaps = []
        self.image_warnings = []
        self.resumptions = []
        self.losses = []
        self.no_prior_pose = []
        self.states = [{}, {}]
        self.first_faults = [0, 0]
        self.first_poses = [0, 0]
        self.sessions = []
        self.active = [None, None]
        self.timeouts = [0, 0]
        self.recovered = [0, 0]
        self.last_submit = {}
        self.project = None

    def read(self, number, line):
        if "controller session " in line or "OEM " in line:
            phase = re.search(r"\b(controller session active|controller session closed|OEM first pose|OEM pose fault) hand=([01])\b", line)
            if phase:
                event, side = phase[1], int(phase[2])
                if event == "controller session active":
                    self.last_submit.pop(side, None)
                    self.last_state.pop(side, None)
                    self.active[side] = {"hand": side, "start": number, "closed": None,
                                         "first_pose": None, "first_fault": None}
                    self.sessions.append(self.active[side])
                elif event == "controller session closed":
                    if self.active[side]:
                        self.active[side]["closed"] = number
                    self.active[side] = None
                    self.last_submit.pop(side, None)
                    self.last_state.pop(side, None)
                elif event == "OEM first pose":
                    self.first_poses[side] += 1
                    if self.active[side]:
                        self.active[side]["first_pose"] = number
                elif "reason=FIRST_POSE" in line:
                    self.first_faults[side] += 1
                    if self.active[side]:
                        self.active[side]["first_fault"] = number
        if "VrxCompat last_submit " in line:
            fields = dict(re.findall(r"(\w+)=([^\s]+)", line))
            hand, loss, target, capture = (int(fields[k]) for k in ("hand", "loss", "target", "capture"))
            if hand not in (0, 1) or not 0 < target < loss or not 0 < capture < loss:
                raise ValueError("Invalid last controller submission")
            self.last_submit[hand] = (loss, target, capture, _vector(fields["body"], 3),
                                      _vector(fields["q"], 4))
            return
        if "SCTRL" in line:
            warning = re.search(r"Image delta time is abnormal:\s*([0-9]+(?:\.[0-9]+)?)", line)
            if warning:
                self.image_warnings.append({"line": number, "interval_ms": round(float(warning[1])*1000, 3)})
            frame = re.search(r"\bFrame (\d+): (\d+)", line)
            if frame:
                index, capture = map(int, frame.groups())
                if self.previous:
                    n, t, start = self.previous
                    if index == n + 1 and capture - t >= 100_000_000:
                        self.gaps.append((start, number, round((capture-t)/1e6, 3)))
                self.previous = index, capture, number
            state = re.search(r"Controller([01]) status: (\w+)", line)
            if state:
                # SCTRL index 0 = type 1 = right. App hand 0 is left.
                side = 1-int(state[1])
                self.last_state[side] = state[2]
                counts = self.states[side]
                counts[state[2]] = counts.get(state[2], 0) + 1
        event = re.search(r"\b(pose_timeout|pose_loss|OEM pose resumed) hand=([01])\b", line)
        if not event:
            return
        hand = int(event[2])
        sample = self.last_submit.pop(hand, None)
        if event[1] == "OEM pose resumed":
            self.recovered[hand] += 1
            gap = re.search(r"gapMs=(\d+) captureDeltaNs=(\d+)", line)
            if gap:
                self.resumptions.append({"line": number, "hand": hand, "gap_ms": int(gap[1]),
                                         "capture_interval_ms": round(int(gap[2])/1e6, 3)})
            return
        record = {"line": number, "hand": hand, "event": event[1],
                  "last_sctrl": self.last_state.get(hand)}
        # In PoseLoop age 0 means last_valid_ns has not been populated for
        # this address/reference. It is not an elapsed tracking timeout.
        if event[1] == "pose_loss" and re.search(r"\bage_ms=0\b", line):
            self.no_prior_pose.append(record)
            return
        if event[1] == "pose_timeout":
            self.timeouts[hand] += 1
        stamp = re.search(r"\btimestamp=(\d+)", line)
        if sample and stamp and int(stamp[1]) == sample[0]:
            loss, target, capture, body, q = sample
            if self.project is None:
                self.project = factory_led_projector()
            record["last_submit"] = {
                "target_before_loss_ms": round((loss-target)/1e6, 3),
                "capture_before_loss_ms": round((loss-capture)/1e6, 3),
                "body_range_mm": round(1000*math.hypot(*body), 2),
                "predicted_leds": self.project(hand, body, q),
                "optical_detection_verified": False,
            }
        self.losses.append(record)

    def summary(self):
        for event in self.losses:
            for start, end, gap in self.gaps:
                if start < event["line"] < end:
                    event["image_gap_ms"] = gap
                    break
        return {"loss_count": len(self.losses), "losses": self.losses[:50],
                "sctrl_states_by_hand": self.states, "first_pose_faults_by_hand": self.first_faults,
                "first_poses_by_hand": self.first_poses, "sessions": self.sessions[:100],
                "timeouts_by_hand": self.timeouts,
                "no_prior_pose_count": len(self.no_prior_pose),
                "no_prior_pose": self.no_prior_pose[:50],
                "reported_recoveries": self.recovered,
                "resumptions": self.resumptions[:100],
                "sctrl_image_warnings": self.image_warnings[:100],
                "sctrl_image_gaps_ms": [gap for _, _, gap in self.gaps[:50]]}


def check_local_points(fields):
    """Verify the measured S1154 body/grip/aim triangle in head coordinates."""
    hand, target = int(fields["hand"]), int(fields["target"])
    if hand not in (0, 1) or target <= 0:
        raise ValueError
    body, grip, aim = [tuple(map(float, fields[k].split(","))) for k in ("body", "grip", "aim")]
    if any(len(p) != 3 or not all(map(math.isfinite, p)) for p in (body, grip, aim)):
        raise ValueError
    # Both S1154 sides have grip (0,-12,8) mm and aim (5,0,0) mm.
    # Each component has up to 0.05 mm of print rounding at each endpoint.
    lengths = (math.dist(body, grip), math.dist(body, aim), math.dist(grip, aim))
    expected = (math.hypot(12, 8), 5, math.hypot(5, 12, 8))
    if any(abs(x*1000-y) > .18 for x, y in zip(lengths, expected)):
        raise ValueError
    left, right = map(float, fields["side_y"].split(","))
    if not (abs(left) <= 1.00001 and abs(right) <= 1.00001 and abs(left-right) <= .00002):
        raise ValueError
    return hand, target, math.hypot(*body)


def inspect_lines(lines, *, allow_legacy=False, required_hand=None):
    errors = []
    trace = TrackingTrace()
    clock = PredictionClock()
    sides = [0, 0]
    counts = [0, 0]
    peaks = [0.0, 0.0]
    head_residuals = [[], []]
    last_target = [0, 0]
    missing_times = 0
    rejected = 0
    local_time = [0, 0]
    local_range = [[], []]
    for number, line in enumerate(lines, 1):
        trace.read(number, line)
        clock.read(number, line)
        if "controller pose align hand=" in line and "result=-116 " in line:
            rejected += 1  # ESTALE, rate-limited log, not an exact frame count.
        if "VrxCompat local hand=" in line:
            try:
                hand, target, distance = check_local_points(dict(re.findall(r"(\w+)=([^\s]+)", line)))
                if target <= local_time[hand]:
                    raise ValueError
                local_time[hand] = target
                local_range[hand].append(distance)
            except (KeyError, ValueError):
                errors.append([number, "invalid_local_calibration_record"])
            continue
        if "controller align hand=" not in line:
            continue
        fields = dict(re.findall(r"(\w+)=([^\s]+)", line))
        try:
            hand = int(fields["hand"])
            if hand not in (0, 1) or fields["source"] != "quest-qvr":
                raise ValueError
            positions = []
            for key in ("quest_head", "lenovo_head", "raw_body", "final_body"):
                xyz = tuple(map(float, fields[key].split(",")))
                if len(xyz) != 3 or not all(map(math.isfinite, xyz)):
                    raise ValueError
                positions.append(xyz)
            quest, vrx, raw, final = positions
            # The world transform keeps the VRX head-to-body distance
            # relative to the transformed VRX head. Report disagreement
            # with the live Quest observer separately.
            reference = quest
            if "room_head" in fields or "room_start" in fields:
                reference = _vector(fields["room_head"], 3)
                if int(fields["room_start"]) <= 0:
                    raise ValueError
                residual = math.dist(reference, quest) * 1000
                if residual > 120 + ROUNDING_MM:
                    errors.append([number, "room_reference_discontinuity"])
                head_residuals[hand].append(residual)
            difference = abs(math.dist(reference, final) - math.dist(vrx, raw)) * 1000
            if not math.isfinite(difference):
                raise ValueError
            side_key = "head_side_y" if "head_side_y" in fields else "side_y"
            if side_key in fields:
                raw_y, final_y = map(float, fields[side_key].split(","))
                if not all(abs(v) <= 1.000002 for v in (raw_y, final_y)):
                    raise ValueError
                if abs(raw_y - final_y) > 0.000002:
                    errors.append([number, "head_relative_roll_changed" if side_key == "head_side_y"
                                   else "gravity_changed"])
                sides[hand] += 1
            if "target_ns" in fields:
                target = int(fields["target_ns"])
                if target <= last_target[hand]:
                    errors.append([number, "non_increasing_target"])
                last_target[hand] = target
            else:
                missing_times += 1
            counts[hand] += 1
            peaks[hand] = max(peaks[hand], difference)
            if difference > ROUNDING_MM:
                errors.append([number, "non_rigid_distance"])
        except (KeyError, ValueError):
            errors.append([number, "invalid_alignment_record"])
    if (min(counts) if required_hand is None else counts[required_hand]) == 0:
        errors.append([None, "missing_hand"])
    if missing_times and (not allow_legacy or missing_times != sum(counts)):
        errors.append([None, "missing_target_time"])
    if any(sides) and sides != counts:
        errors.append([None, "partial_gravity_evidence"])
    return {"passed": not (errors or trace.losses or trace.no_prior_pose or clock.errors
                           or any(trace.first_faults)),
            "geometry_passed": not errors, "prediction_clock": clock.summary(),
            "local_points_by_hand": [len(r) for r in local_range],
            "source_body_range_m": [[round(min(r), 4), round(max(r), 4)] if r else None
                                    for r in local_range],
            "tracking": trace.summary(), "gravity_samples_by_hand": sides, "samples_by_hand": counts,
            "max_distance_change_mm": [round(x, 4) for x in peaks],
            "max_head_disagreement_mm": [round(max(x), 3) if x else None for x in head_residuals],
            "missing_target_times": missing_times, "stale_rejection_log_lines": rejected,
            "errors": errors[:10], "error_count": len(errors), "physical_alignment_verified": False}


def replay_ring_models(lines, frames, system_ext, interval, required_hand=None):
    """Project installed JEDI geometry on recorded gravity, without assuming a horizontal desk."""
    sys.path[:0] = [str(ROOT / "toolchain/local/python-ext4"), str(ROOT / "src/system_ext/config")]
    try:
        from ext4 import Volume
        import controller_models as models
        import controller_ring as ring
        import vrx_controller_geometry as geometry
    finally:
        del sys.path[:2]
    with system_ext.open("rb") as stream:
        volume = Volume(stream)
        models.verify(volume)
        overlay = volume.inode_at(models.APK).open().read()
    hands = (0, 1) if required_hand is None else (required_hand,)
    samples = {hand: {} for hand in hands}
    for line in lines:
        match = re.search(r"VrxCompat contact hand=([01]) target=(\d+) ", line)
        if not match or int(match[1]) not in samples:
            continue
        hand, time = map(int, match.groups())
        if not interval[0] <= time <= interval[1]:
            continue
        fields = dict(re.findall(r"(\w+)=([^\s]+)", line))
        up = _vector(fields["up"], 3)
        if time in samples[hand] or abs(math.hypot(*up) - 1) > 1e-4:
            raise ValueError("Duplicate target or invalid gravity vector")
        samples[hand][time] = (fields["ref"], ring.unit(up))
    grip = frames["grip"]
    leds = geometry.ring_vertices(geometry.SCTRL_CONFIG.read_bytes())
    results = {}
    with ZipFile(io.BytesIO(overlay)) as package:
        for name, original, _ in models.inputs():
            if not name.startswith("jedi_"):
                continue
            side = name.split("_")[1]
            hand = models.SIDES.index(side)
            if hand not in hands:
                continue
            records = samples[hand].values()
            if len(records) < 2 or len({ref for ref, _ in records}) != 1:
                raise ValueError(f"Need multiple contacts in a single reference for {side}")
            data = package.read(f"res/raw/vrx_{name}.asset")
            stats = {"contacts": len(records)}
            for key, raw in (("stock_glb", original), ("installed_glb", data)):
                # Both views use the installed grip. This isolates the contribution
                # of the GLB and does not infer which model the live shell loaded.
                _, vertices = ring.body(*ring.unpack(raw))
                fitted = ring.fit(vertices)
                q = ring.unit(grip[:4])
                normal = ring.rotate(q, fitted.normal)
                points = [ring.add(ring.rotate(q, p), grip[4:]) for p in vertices]
                angles, gaps = [], []
                for _, up in records:
                    angles.append(math.degrees(math.acos(max(-1., min(1., ring.dot(up, normal))))))
                    low = min(ring.dot(up, p) for p in points)
                    gaps.append(1000 * (low - min(ring.dot(up, p) for p in leds[hand])))
                stats[key] = {"tilt_deg_range": [round(f(angles), 3) for f in (min, max)],
                              "lowest_minus_led_mm_range": [round(f(gaps), 3) for f in (min, max)]}
            results[side] = stats
    return {"jedi": results, "physical_alignment_verified": False, "runtime_model_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="UTF-8 logcat from one controller service session")
    parser.add_argument("--allow-legacy", action="store_true", help="Accept logs without target_ns")
    parser.add_argument("--odm", type=Path, help="Replay local and local_q against an offline ODM image")
    parser.add_argument("--system-ext", type=Path, help="Compare packaged JEDI rings on stationary samples")
    parser.add_argument("--stationary-targets", nargs=2, type=int, metavar=("FIRST_NS", "LAST_NS"),
                        help="Report ring drift only in a known stationary-controller interval")
    parser.add_argument("--hand", choices=("left", "right"),
                        help="Require geometry samples for one hand. Still report loss on either side.")
    args = parser.parse_args()
    if args.system_ext and not (args.odm and args.stationary_targets):
        parser.error("--system-ext needs --odm and --stationary-targets")
    with args.log.open(encoding="utf-8-sig", errors="replace") as stream:
        report = inspect_lines(stream, allow_legacy=args.allow_legacy,
                               required_hand={"left": 0, "right": 1}.get(args.hand))
        if args.odm:
            stream.seek(0)
            frames = frames_from_image(args.odm)
            replay = replay_frames(stream, frames, {"left": 0, "right": 1}.get(args.hand))
            report["openxr_replay"] = replay
            report["passed"] = report["passed"] and replay["passed"]
        if args.stationary_targets:
            stream.seek(0)
            report["stationary_drift"] = stationary_drift(
                stream, *args.stationary_targets, required_hand={"left": 0, "right": 1}.get(args.hand))
            if args.system_ext:
                stream.seek(0)
                report["model_projection"] = replay_ring_models(
                    stream, frames, args.system_ext, args.stationary_targets,
                    required_hand={"left": 0, "right": 1}.get(args.hand))
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
