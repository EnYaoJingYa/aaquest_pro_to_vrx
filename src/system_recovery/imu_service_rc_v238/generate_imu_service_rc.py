"""Recreate only the historical V238-derived ordinary IMU startup file."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import stat


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
MEMBER = "etc/init/vrx-meta-imu-service.rc"
EXPECTED_BYTES = 461
EXPECTED_SHA256 = "2b930c7ae67f6ade870f6a0beb0992fba27ad3bf9785848c8b7e356b906869d1"
LEGACY_TEMPLATE_SOURCE_SHA256 = "711de673a2ff5407546995545321f9642a7fc72df9a1ccff0ef2b1cc92bce51d"


def exact_template() -> bytes:
    with (HERE / "vrx-meta-imu-service.rc.in").open("rb") as stream:
        data = stream.read(EXPECTED_BYTES + 1)
    if len(data) != EXPECTED_BYTES or hashlib.sha256(data).hexdigest() != EXPECTED_SHA256:
        raise ValueError("Pinned IMU init template does not match")
    text = data.decode("ascii")
    # This lane creates an ordinary lifecycle declaration, never policy or trust controls.
    if re.search(r"\b(?:adb|usb|debuggable|auth|authorization|verity|avb|bootloader|key|trust|setenforce|chmod|chown|mount|capabilities|socket|setprop)\b", text, re.I):
        raise ValueError("Template is outside the ordinary lifecycle scope")
    names = []
    starts = []
    triggers = 0
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        part = line.split()
        directive = part[0]
        if not line[0].isspace():
            if directive == "service" and len(part) == 3 and part[2] == "/system_ext/bin/vrx-meta-imu-service":
                names.append(part[1])
            elif directive == "on":
                triggers += 1
            else:
                raise ValueError("Unexpected top-level IMU startup instruction")
        elif directive == "start" and len(part) == 2:
            starts.append(part[1])
        elif directive in ("class", "user", "group", "interface", "restart_period"):
            if directive in ("user", "group") and {"root", "shell", "0"} & set(part[1:]):
                raise ValueError("Privileged identity is outside this recipe's scope")
        else:
            raise ValueError("Unexpected IMU startup option")
    if names != ["vrx-meta-imu-service"] or triggers != 2 or starts != [names[0], "vrx-ssc-imu-temperature"]:
        raise ValueError("Unexpected IMU lifecycle shape")
    return data


def normal_directory(directory: Path) -> None:
    try:
        flags = directory.lstat()
    except FileNotFoundError:
        directory.mkdir()
        flags = directory.lstat()
    if not stat.S_ISDIR(flags.st_mode) or getattr(flags, "st_file_attributes", 0) & 0x400:
        raise ValueError("Build directory must be a local non-reparse directory")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-id", required=True)
    a = p.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,50}", a.run_id):
        p.error("Use a unique simple run identifier")
    content = exact_template()
    output_root = PROJECT / "out/system_recovery/imu_service_rc_v238"
    for directory in (PROJECT, PROJECT / "out", output_root.parent, output_root):
        normal_directory(directory)
    output = output_root / a.run_id
    output.mkdir(exist_ok=False)
    target = output / Path(MEMBER).name
    with target.open("xb") as stream:
        stream.write(content)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    if digest != EXPECTED_SHA256:
        raise ValueError("Local output failed pinned identity check")
    report = {
        "mode": "ordinary_component_only",
        "member": MEMBER,
        "stock_operation": "add",
        "bytes": len(content),
        "sha256": digest,
        "target_filesystem_metadata": {"mode": "0644", "uid": 0, "gid": 0},
        "source_builder_sha256": LEGACY_TEMPLATE_SOURCE_SHA256,
        "source_family": "V238 build_vrx_lens_sample -> build_vrx_meta_camera_rom.IMU_INIT_RC",
        "matches_independently_measured_B_identity": True,
        "readback_used_as_build_input": False,
        "image_created": False,
        "deployment_eligible": False,
    }
    with (output / "receipt.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(json.dumps({"artifact": str(target.relative_to(PROJECT)), **report}))


if __name__ == "__main__":
    main()
