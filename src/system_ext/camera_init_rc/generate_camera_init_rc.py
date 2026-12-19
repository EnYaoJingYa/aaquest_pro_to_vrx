"""Generate the verified SYSTEM_EXT_B camera-service init declaration."""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
NAME = "vrx-meta-camera-service.rc"
EXPECTED_SIZE = 295
EXPECTED_SHA256 = "2da4b6c35c193c7d6612cdc1b923bfce314e3a783332a544c0f93167ff40be59"

SERVICE = {
    "name": "vrx-meta-camera-service",
    "path": "/system_ext/bin/vrx-meta-camera-service",
    "class": "late_start",
    "disabled": True,
    "user": "system",
    "group": "system camera graphics",
    "restart_period": 8,
}

TRIGGER = {
    "condition": (
        "property:sys.boot_completed=1 && "
        "property:init.svc.vrx-qvr-camera-verify=stopped"
    ),
    "command": "start vrx-meta-camera-service",
}


def render() -> bytes:
    """Render the exact lifecycle declaration without adding a HAL interface line."""
    service = SERVICE
    if service["disabled"] is not True:
        raise ValueError("Camera service must remain a disabled late-start service")
    lines = [
        f"service {service['name']} {service['path']}",
        f"    class {service['class']}",
        "    disabled",
        f"    user {service['user']}",
        f"    group {service['group']}",
        f"    restart_period {service['restart_period']}",
        "",
        f"on {TRIGGER['condition']}",
        f"    {TRIGGER['command']}",
    ]
    return ("\n".join(lines) + "\n").encode("ascii")


def write_rc(output_dir: Path) -> Path:
    output_dir = output_dir.resolve()
    if not output_dir.is_relative_to(ROOT / "out"):
        raise ValueError("Generated output must stay under the ignored out/ directory")
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / NAME
    data = render()
    if len(data) != EXPECTED_SIZE or sha256(data).hexdigest() != EXPECTED_SHA256:
        raise ValueError("Generated camera init declaration changed identity")
    with target.open("xb") as stream:
        stream.write(data)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        target = write_rc(args.output_dir)
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}")
        return 2
    print(target.relative_to(ROOT).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
