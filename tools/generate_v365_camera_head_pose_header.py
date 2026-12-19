"""Generate only the V365 Build2 service's private head-pose include."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import stat
import sys


RECEIPT_SHA256 = "ccddb23e125579558ffc9abda474d1f2b5fa7de7f706d86286e5e6680b7e8adf"
NAME = "vrx_qvr_camera_factory_head.h"
LIMIT = 32 * 1024 * 1024
CHECKOUT = Path(__file__).resolve().parent.parent


def local(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if str(path).startswith(("\\\\", "//")) or str(resolved).startswith(("\\\\", "//")):
        raise ValueError("Network paths are not accepted.")
    return resolved


def read_file(path: Path) -> bytes:
    path = local(path)
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("Expected a regular local file.")
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("File exceeds input limit.")
    return data


def verified_tracking(receipt: Path, tracking: Path) -> dict:
    data = read_file(receipt)
    if sha256(data).hexdigest() != RECEIPT_SHA256:
        raise ValueError("Build2 receipt SHA-256 does not match.")
    expected = json.loads(data)["service_host"]["factory_tracking_config_sha256"]
    source = read_file(tracking)
    if sha256(source).hexdigest() != expected:
        raise ValueError("Tracking input SHA-256 does not match.")
    return json.loads(source)


def read_factory_head_calibration(factory_tracking: dict) -> dict:
    sensor = factory_tracking["sensor"]
    if sensor.get("imu2DisplayTransform") is not None:
        raise ValueError("The original runtime uses a different calibration path")
    for field in ("sensorOrientationCorrect", "sensorHeadOffset"):
        if len(sensor[field]) != 3 or not all(isfinite(value) for value in sensor[field]):
            raise ValueError(f"Invalid factory tracking calibration {field}")
    return sensor


def factory_central_pupil_frame(frustum: dict) -> dict:
    """Bind the nominal CPF for the native runtime's parallel, centered stereo views."""
    left = frustum["leftFrustumPosition"]
    right = frustum["rightFrustumPosition"]
    left_rotation = frustum["leftFrustumRotation"]
    right_rotation = frustum["rightFrustumRotation"]
    if (len(left) != 3 or len(right) != 3 or not left[0] < 0 < right[0]
            or left[0] != -right[0] or left[1:] != [0, 0] or right[1:] != [0, 0]
            or left_rotation != [0, 0, 0, 1] or right_rotation != left_rotation):
        raise ValueError("Native eyes do not establish the reviewed headset-centered CPF")
    return {"type": "CentralPupilFrameXRightYUpZBackward", "child_label": "VRX-nominal-CPF",
            "left_view_m": left, "right_view_m": right,
            "cpf_from_head_xyzw": [-float(v) for v in left_rotation[:3]] + [float(left_rotation[3])],
            "head_origin_in_cpf_m": [-(a + b) / 2 for a, b in zip(left, right, strict=True)]}


def render(factory_tracking: dict) -> bytes:
    sensor = read_factory_head_calibration(factory_tracking)
    cpf = factory_central_pupil_frame(factory_tracking["frustum"])
    orientation = ", ".join(repr(float(value)) for value in sensor["sensorOrientationCorrect"])
    offset = ", ".join(repr(float(value)) for value in sensor["sensorHeadOffset"])
    cpf_rotation = ", ".join(map(repr, cpf["cpf_from_head_xyzw"]))
    cpf_offset = ", ".join(map(repr, cpf["head_origin_in_cpf_m"]))
    text = (
        "#pragma once\n#include <array>\nnamespace vrx {\n"
        f"inline constexpr std::array<double, 3> factory_camera_head_orientation_degrees{{{orientation}}};\n"
        f"inline constexpr std::array<double, 3> factory_camera_head_offset_m{{{offset}}};\n"
        f"inline constexpr std::array<double, 4> factory_cpf_from_head_xyzw{{{cpf_rotation}}};\n"
        f"inline constexpr std::array<double, 3> factory_head_origin_in_cpf_m{{{cpf_offset}}};\n"
        "}\n"
    )
    # Build2 used Windows Path.write_text with ASCII and default newline.
    return text.replace("\n", "\r\n").encode("ascii")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--receipt", required=True, type=Path)
    p.add_argument("--tracking-json", required=True, type=Path)
    p.add_argument("--output-dir", required=True, type=Path,
                   help="Private owner-only staging outside the checkout.")
    p.add_argument("--confirm-authorized-local-inputs", required=True, action="store_true")
    args = p.parse_args(argv)
    try:
        out = local(args.output_dir)
        if not out.is_dir() or out.is_relative_to(CHECKOUT):
            raise ValueError("Output must be an existing private staging directory.")
        target = out / NAME
        if target.exists() or target.is_symlink():
            raise ValueError("Refusing to overwrite existing output.")
        header = render(verified_tracking(args.receipt, args.tracking_json))
        with target.open("xb") as f:
            f.write(header)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, UnicodeError):
        print("ERROR: Private head-pose inputs or output failed validation.", file=sys.stderr)
        return 2
    print("Generated private Build2 service head-pose include.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
