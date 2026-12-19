"""Generate the verified SYSTEM_EXT_B framework VINTF manifest from source."""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
NAME = "manifest.xml"
EXPECTED_SIZE = 739
EXPECTED_SHA256 = "9a4b9329ad2825eac07c14b5bdcbb64f0ea7e6091d8f3681857c7537ac3b58ab"

VENDOR_NDK_VERSIONS = (32, 30)
HIDL_DECLARATIONS = (
    (
        "vendor.oculus.hardware.sensors_java",
        ("@1.0::IPowerstate/default",),
    ),
    (
        "vendor.oculus.hardware.devicecert",
        ("@1.0::IDeviceCert/default",),
    ),
    (
        "vendor.oculus.hardware.sensors",
        (
            "@1.0::IControllerProvider/default",
            "@1.0::IImu/default",
            "@1.0::ICameraProvider/default",
            "@1.0::IIad/default",
        ),
    ),
)


def render() -> bytes:
    """Render the exact framework manifest consumed with the VRX providers."""
    if tuple(VENDOR_NDK_VERSIONS) != (32, 30):
        raise ValueError("Unexpected VNDK version pair")
    lines = ['<manifest version="4.0" type="framework">']
    for version in VENDOR_NDK_VERSIONS:
        lines.extend(("    <vendor-ndk>", f"        <version>{version}</version>", "    </vendor-ndk>"))
    declarations = []
    for name, instances in HIDL_DECLARATIONS:
        qualifiers = "".join(f"<fqname>{item}</fqname>" for item in instances)
        declarations.append(
            f'<hal format="hidl"><name>{name}</name>'
            f"<transport>hwbinder</transport>{qualifiers}</hal>"
        )
    lines.append("".join(declarations) + "</manifest>")
    return ("\n".join(lines) + "\n").encode("ascii")


def write_manifest(output_dir: Path) -> Path:
    output_dir = output_dir.resolve()
    if not output_dir.is_relative_to(ROOT / "out"):
        raise ValueError("Generated output must stay under the ignored out/ directory")
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / NAME
    data = render()
    if len(data) != EXPECTED_SIZE or sha256(data).hexdigest() != EXPECTED_SHA256:
        raise ValueError("Generated VINTF manifest changed identity")
    with target.open("xb") as stream:
        stream.write(data)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        target = write_manifest(args.output_dir)
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}")
        return 2
    print(target.relative_to(ROOT).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
