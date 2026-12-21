"""S1154 sensor geometry for Quest optical tracking, OpenXR and controller models."""
from hashlib import sha256
import json
import math
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[3]
SCTRL_CONFIG = ROOT / "inputs/vrx_1154/filesystem/vendor/etc/qvr/ivctrl.yaml"
SCTRL_PIN = "6d3273c9bddb538938c0e7cf0cd4a39edba4d5fa1d061f7e56e12000c1922a36"


def factory_hands():
    """Read the locked CMS records in the same left/right order as the radio adapter."""
    root = ROOT / "src/system_ext"
    key = "gateway_native/sources/vrx_controller_factory.h"
    source = (root / "controller" / key).read_bytes()
    lock = json.loads((root / "controller-source-lock.json").read_bytes())
    if sha256(source).hexdigest() != lock["sha256"][key]:
        raise ValueError("Unverified S1154 controller frame source")
    hands = [json.loads(row) for row in re.findall(rb'R"vrx\((.+?)\)vrx"', source)]
    if [h["hand"] for h in hands] != ["Left", "Right"] or any(
            h["format"] != "Lenovo.VRX.1154" for h in hands):
        raise ValueError("Expected S1154 left and right controller records")
    return hands


def body_markers(raw):
    """Return all 14 LED positions and outward normals per hand, in Quest controller body axes."""
    if sha256(raw).hexdigest() != SCTRL_PIN:
        raise ValueError("Unexpected S1154 controller geometry")
    records = factory_hands()
    for field, key in ((b"leds_pos", "ledMeters"), (b"leds_normal", "ledNormals")):
        rows = re.findall(field + rb":\s*\[([^\]]+)\]", raw)
        if len(rows) != 2:
            raise ValueError("Missing SCTRL marker array")
        # SCTRL imu0 is right. CMS and the adapter use left first.
        for hand, row in zip(records, reversed(rows), strict=True):
            values = [float(x) for x in row.split(b",")]
            if len(values) != 42 or [values[i:i+3] for i in range(0, 42, 3)] != hand[key]:
                raise ValueError(f"CMS {hand['hand']} {key} differs from the SCTRL model")

    def body(v):
        # S1154 Pose::to_qvr_pose emits columns (Z,-X,-Y).
        # libprediction right-multiplies by Rz(-90), giving (X,Z,-Y).
        # Apply the inverse basis to local coordinates, never to a world pose.
        x, y, z = v
        return x, z, -y

    return tuple(tuple((body(p), body(n)) for p, n in zip(
        h["ledMeters"], h["ledNormals"], strict=True)) for h in records)


def ring_vertices(raw: bytes) -> tuple[tuple[tuple[float, ...], ...], ...]:
    """Return physical outer LED positions in Quest slot order, left then right."""
    rings = []
    for hand, markers in enumerate(body_markers(raw)):
        # Left starts on the inner row, right starts on the outer row.
        leds = [p for p, _ in markers]
        outer, inner = leds[1-hand::2], leds[hand::2]
        if min(y-z for _, y, z in outer) <= max(y-z for _, y, z in inner):
            raise ValueError("Unexpected S1154 outer ring")
        rings.append(tuple(outer))
    return tuple(rings)


def tracking_profiles():
    """Use the controller IMU output basis for the v74 optical solver."""
    # Identity IMU and lens entries are part of the v74 parser contract.
    # S1154 returns physical units. No grip or aim transform belongs in the IMU stream.
    identity = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
    profiles = []
    for markers in body_markers(SCTRL_CONFIG.read_bytes()):
        obj = {"AccCalibration": identity, "GyroCalibration": identity,
               "ImuPosition": [0, 0, 0], "Lensing": {"Model0": [4, 0, 0, 0, 0]},
               "ModelPoints": {f"Point{i}": [*p, *n, 0, 0, 0]
                               for i, (p, n) in enumerate(markers)}}
        profiles.append(json.dumps({"TrackedObject": obj}, allow_nan=False, separators=(",", ":")))
    return profiles


def tracking_header():
    lines = ["#pragma once", "namespace vrx {"]
    for hand, profile in zip(("Left", "Right"), tracking_profiles(), strict=True):
        lines.append(f'inline constexpr char kQuestVrx{hand}Calibration[] = R"json({profile})json";')
    return ("\n".join([*lines, "}", ""])).encode("ascii")


def verify_installed_profiles(binary):
    for profile in tracking_profiles():
        if binary.count(profile.encode("ascii") + b"\0") != 1:
            raise ValueError("Controller ELF lacks the expected body-space LED calibration")


def controller_frames():
    """Read the same locked factory record as the controller provider."""
    hands = factory_hands()
    frames = {}
    for role in ("grip", "aim"):
        record = hands[0][role]
        if record != hands[1][role]:
            raise ValueError("S1154 shared interaction anchors require identical local frames")
        pitch, yaw, roll = record["rotationDegrees"]
        offset = record["offsetMeters"]
        if (yaw or roll or not math.isfinite(pitch) or len(offset) != 3 or
                not all(math.isfinite(x) and abs(x) < 0.2 for x in offset)):
            raise ValueError("Unexpected S1154 local frame")
        half = math.radians(pitch) / 2
        frames[role] = (math.sin(half), 0., 0., math.cos(half), *offset)
    return frames
