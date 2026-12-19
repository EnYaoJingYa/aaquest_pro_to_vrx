"""Generate the verified SYSTEM_EXT_B camera profile from source constants.

The profile is a text protocol consumed by vrx-meta-camera-service.  The
historical generator assembled it from the measured VRX camera orientation
table and the FromFile calibration mode.  Keeping the specification in source
removes any dependency on an old image, manual readback, or temporary file.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[3]
NAME = "vrx-meta-camera.profile"
EXPECTED_SIZE = 175
EXPECTED_SHA256 = "0880d8452ddf2262bd5722affcb0fdfb10b72118f02dd921745e4aca2f84853f"

SPEC = {
    "version": 9,
    "calibration_class": "FromFile",
    "target": "1154",
    "model": "FISHEYE_4_PARAMETERS_to_KannalaBrandtK3",
    "stream_count": 8,
    "camera_system": "worldTracking",
    "qvr_channels": (0, 0),
    "orientation_codes": (
        ("trackingA", 2),
        ("trackingB", 4),
        ("ctrl-trackingA", 1),
        ("ctrl-trackingB", 1),
    ),
}


def render() -> bytes:
    """Return the exact ASCII profile supported by the V365 camera service."""
    version = SPEC["version"]
    if type(version) is not int or version != 9:
        raise ValueError("Unsupported camera profile protocol version")
    channels = SPEC["qvr_channels"]
    if channels != (0, 0):
        raise ValueError("VRX QVR exposes no selectable Syncboss channels")
    codes = SPEC["orientation_codes"]
    if tuple(name for name, _ in codes) != (
        "trackingA",
        "trackingB",
        "ctrl-trackingA",
        "ctrl-trackingB",
    ):
        raise ValueError("Unexpected VRX camera order")
    if tuple(code for _, code in codes) != (2, 4, 1, 1):
        raise ValueError("Unexpected reviewed native orientation codes")
    lines = [
        f"vrx1154-v74-camera {version}",
        '"{}" "{}" "{}" "{}" "{}"'.format(
            SPEC["calibration_class"],
            SPEC["target"],
            SPEC["model"],
            SPEC["stream_count"],
            SPEC["camera_system"],
        ),
        f"{channels[0]} {channels[1]}",
    ]
    lines.extend(f'{name} "" {code}' for name, code in codes)
    return ("\n".join(lines) + "\n").encode("ascii")


def write_profile(output_dir: Path) -> Path:
    output_dir = output_dir.resolve()
    if not output_dir.is_relative_to(ROOT / "out"):
        raise ValueError("Generated output must stay under the ignored out/ directory")
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / NAME
    data = render()
    if len(data) != EXPECTED_SIZE or sha256(data).hexdigest() != EXPECTED_SHA256:
        raise ValueError("Generated camera profile does not match the reviewed identity")
    with target.open("xb") as stream:
        stream.write(data)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        target = write_profile(args.output_dir)
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}")
        return 2
    print(target.relative_to(ROOT).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
