"""Render the V365 Build2 camera header from explicitly authorized local inputs.

No image extraction, device access, dependency discovery, output overwrite or
printing of calibration contents. Output is private and must stay out of Git.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from math import cos, hypot, isfinite, sin
from pathlib import Path
import re
import stat
import sys
from xml.etree import ElementTree


RECEIPT_SHA256 = "ccddb23e125579558ffc9abda474d1f2b5fa7de7f706d86286e5e6680b7e8adf"
HEADER_NAME = "vrx_qvr_camera_factory_calibration.h"
MAX_INPUT_BYTES = 32 * 1024 * 1024
PROJECT = Path(__file__).resolve().parent.parent


class InputError(ValueError):
    """An expected refusal, with no private data in the exception message."""


def local_path(path: Path) -> Path:
    if str(path).startswith(("\\\\", "//")):
        raise InputError("Network paths are not accepted.")
    resolved = path.resolve(strict=True)
    if str(resolved).startswith(("\\\\", "//")):
        raise InputError("Network paths are not accepted.")
    return resolved


def read_local(path: Path, label: str) -> bytes:
    candidate = local_path(path)
    if not stat.S_ISREG(candidate.stat().st_mode):
        raise InputError(f"{label} must be a regular local file.")
    with candidate.open("rb") as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise InputError(f"{label} exceeds the input limit.")
    return raw


def checked_inputs(receipt: Path, camera: Path, tracking: Path) -> tuple[bytes, dict]:
    receipt_bytes = read_local(receipt, "Build2 receipt")
    if hashlib.sha256(receipt_bytes).hexdigest() != RECEIPT_SHA256:
        raise InputError("Build2 receipt does not match the historical manifest.")
    host = json.loads(receipt_bytes)["service_host"]
    pins = (host["factory_camera_xml_sha256"], host["factory_tracking_config_sha256"])
    if not all(isinstance(pin, str) and re.fullmatch(r"[0-9a-f]{64}", pin) for pin in pins):
        raise InputError("Required Build2 input pins are missing or invalid.")
    camera_raw = read_local(camera, "Camera XML")
    if hashlib.sha256(camera_raw).hexdigest() != pins[0]:
        raise InputError("Camera XML does not match the Build2 input pin.")
    tracking_raw = read_local(tracking, "Tracking JSON")
    if hashlib.sha256(tracking_raw).hexdigest() != pins[1]:
        raise InputError("Tracking JSON does not match the Build2 input pin.")
    tracking_config = json.loads(tracking_raw)
    if not isinstance(tracking_config, dict):
        raise InputError("Tracking JSON must contain the verified configuration object.")
    return camera_raw, tracking_config


def render_header(raw: bytes, tracking: dict, modified: int) -> bytes:
    """Use the historical Build2 transforms, field order, rounding and formatting."""
    def vector(value: str, count: int) -> list[float]:
        components = [float(component) for component in value.split()]
        if len(components) != count or not all(isfinite(component) for component in components):
            raise InputError("Invalid factory camera calibration vector.")
        return components

    def initializer(values: list[float]) -> str:
        return "{" + ", ".join(map(repr, values)) + "}"

    root = ElementTree.fromstring(raw)
    rig_serial = root.get("deviceUID", "")
    if (not rig_serial.isascii() or not rig_serial.isdecimal() or
            tracking.get("serialNumber") != rig_serial):
        raise InputError("Camera rig identity does not agree across the two inputs.")
    cameras = root.findall("Camera")
    state = root.find("SFConfig/Stateinit")
    if state is None:
        raise InputError("Original tracking-body calibration is missing.")
    axis_angle = vector(state.attrib["ombc"], 3)
    reference_translation = vector(state.attrib["tbc"], 3)
    angle = hypot(*axis_angle)
    scale = sin(angle / 2) / angle if angle else 0.5
    reference_rotation = [value * scale for value in axis_angle] + [cos(angle / 2)]
    names = ("trackingA", "trackingB", "ctrl-trackingA", "ctrl-trackingB", "rgb-left", "rgb-right")
    if tuple(camera.attrib["cam_name"] for camera in cameras) != names:
        raise InputError("Unexpected factory camera ordering.")
    records = []
    color_readout_ns = []
    for name, camera in zip(names, cameras, strict=True):
        fields = {element.tag: element.attrib for element in camera}
        optics = fields["Calibration"]
        width, height = map(int, optics["size"].split())
        focal = vector(optics["focal_length"], 2)
        principal = vector(optics["principal_point"], 2)
        radial = vector(optics["radial_distortion"], 6)
        if (optics["model"] != "FISHEYE_4_PARAMETERS" or any(radial[4:])
                or min(width, height, *focal) <= 0):
            raise InputError("Unsupported factory optics.")
        rig = fields["Rig"]
        rotation = vector(rig["rowMajorRotationMat"], 9)
        translation = vector(rig["translation"], 3)
        delta, = vector(fields["TimeAlignment"]["delta"], 1)
        if name in ("rgb-left", "rgb-right"):
            shutter = fields["RollingShutter"]
            line_seconds, = vector(shutter["linetime"], 1)
            if shutter["isRollingShutter"] != "true" or not 0 < line_seconds * (height - 1) < 1 / 90:
                raise InputError("Invalid 90 Hz rolling shutter.")
            color_readout_ns.append(round(line_seconds * (height - 1) * 1e9))
        values = [initializer(v) for v in (focal, principal, radial[:4], rotation, translation)]
        records.append(f'    {{"{name}", {width}, {height}, {", ".join(values)}, {delta!r}}},\n')
    text = (
        "#pragma once\n#include \"vrx_qvr_camera.h\"\nnamespace vrx {\n"
        f'inline constexpr char factory_camera_rig_serial[] = "{rig_serial}";\n'
        f"inline constexpr int64_t factory_camera_mtime = {modified};\n"
        "inline constexpr char factory_camera_timestamp[] = "
        f'"{datetime.fromtimestamp(modified, timezone.utc):%Y-%m-%dT%H:%M:%SZ}";\n'
        "inline constexpr std::array<double, 4> factory_body_from_tracking_a_xyzw"
        f"{initializer(reference_rotation)};\n"
        "inline constexpr std::array<double, 3> factory_tracking_a_origin_in_body_m"
        f"{initializer(reference_translation)};\n"
        "inline constexpr std::array<uint64_t, 2> factory_rgb_readout_ns"
        f"{initializer(color_readout_ns)};\n"
        "inline constexpr QvrCameraCalibration factory_camera_calibration[]{\n"
        + "".join(records) + "};\n}  // namespace vrx\n"
    )
    # The archived Build2 invocation used Windows Path.write_text with native CRLF.
    return text.replace("\n", "\r\n").encode("ascii")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, required=True, help="Original Build2 build.json.")
    parser.add_argument("--camera-xml", type=Path, required=True, help="Explicit authorized local XML.")
    parser.add_argument("--tracking-json", type=Path, required=True, help="Explicit authorized local JSON.")
    parser.add_argument("--original-inode-mtime", type=int, required=True,
                        help="Original calibration inode mtime in Unix seconds; not copy time.")
    parser.add_argument("--output-dir", type=Path, required=True,
                        help="Existing private local staging directory outside the source checkout.")
    parser.add_argument("--confirm-authorized-local-inputs", action="store_true", required=True,
                        help="Confirm rights to use both files and that output dir is owner-only.")
    args = parser.parse_args(argv)
    try:
        if not 0 <= args.original_inode_mtime <= 0xFFFFFFFF:
            raise InputError("Original inode mtime is outside the supported second range.")
        outdir = local_path(args.output_dir)
        if not outdir.is_dir() or outdir.is_relative_to(PROJECT):
            raise InputError("Use a private staging directory outside the source checkout.")
        destination = outdir / HEADER_NAME
        if destination.exists() or destination.is_symlink():
            raise InputError("Output already exists; refusing overwrite.")
        raw, tracking = checked_inputs(args.receipt, args.camera_xml, args.tracking_json)
        header = render_header(raw, tracking, args.original_inode_mtime)
        with destination.open("xb") as stream:
            stream.write(header)
    except InputError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, OverflowError, ElementTree.ParseError):
        print("ERROR: Missing, unreadable or invalid authorized input/output; nothing verified.",
              file=sys.stderr)
        return 2
    print("Generated private header candidate; Build2 binary equality has not been verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
