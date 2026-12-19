"""Generate and compare one ordinary ODM clocks declaration, never a firmware image."""
from __future__ import annotations

import argparse
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any

PROJECT = Path(__file__).resolve().parents[3]
TARGET_XML = "/etc/vintf/manifest.xml"
OUTPUT_NAME = "manifest.xml"
RELEASE_BYTES = 224
RELEASE_SHA = "ab4af4376b0a5d0235da8acb3725bf0375edc7b4c00686305a15646f702e495a"
ORIGIN_SHA = "39d6057bf183413a3a39d10eeb9230f4966f60f33747e5892a806cdb0bd8ecf2"
FACTORY_SUPER = "vrx_device_firmware_backup/GeekFlashTool_Readback_20261116195558772/super.img"
FACTORY_TABLE_SHA = "f5558562229acfba9f7a0e11763612cf63261af3684bffb3b65f7b5f1dcccb9d"
ODM_B_BYTES = 83_886_080
WINDOWS_REPARSE_POINT = 0x400

# These three declarative values come from the reviewed historical VINTF literal.
CLOCK_HAL_NAME = "vendor.oculus.hardware.clocks"
CLOCK_TRANSPORT = "hwbinder"
CLOCK_INSTANCE = "@1.0::IClocks/default"


def require(condition: bool, message: str) -> None:
    """Reject ambiguous inputs without creating a partial success receipt."""
    if not condition:
        raise ValueError(message)


def fingerprint(path: os.stat_result) -> tuple[int, int, int, int]:
    """Return an identity for detecting a changed open reference."""
    return path.st_dev, path.st_ino, path.st_size, path.st_mtime_ns


def check_directory(path: Path) -> None:
    """Reject a linked or non-directory component of an absolute path."""
    require(path.is_absolute(), "An absolute run directory is required")
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        require(stat.S_ISDIR(info.st_mode) and not
                getattr(info, "st_file_attributes", 0) & WINDOWS_REPARSE_POINT,
                f"Unexpected directory: {component}")


def render_manifest() -> bytes:
    """Render the authored clocks declaration with exact ASCII LF formatting."""
    text = (
        '<manifest version="1.0" type="device">\n'
        '    <hal format="hidl">\n'
        f'        <name>{CLOCK_HAL_NAME}</name>\n'
        f'        <transport>{CLOCK_TRANSPORT}</transport>\n'
        f'        <fqname>{CLOCK_INSTANCE}</fqname>\n'
        '    </hal>\n'
        '</manifest>\n'
    )
    data = text.encode("ascii")
    require(len(data) == RELEASE_BYTES and sha256(data).hexdigest() == RELEASE_SHA,
            "Rendered manifest differs from the reviewed historical source")
    return data


def build(run: Path) -> dict[str, Any]:
    """Build the XML without opening either firmware reference or an old output."""
    check_directory(run.parent)
    data = render_manifest()
    try:
        run.mkdir(exist_ok=False)
    except FileExistsError as exc:
        raise ValueError("Run directory already exists") from exc
    target = run / OUTPUT_NAME
    with target.open("xb") as output:
        require(output.write(data) == len(data), "Incomplete manifest write")
    return {
        "status": "ordinary_xml_built",
        "output": str(target),
        "bytes": len(data),
        "sha256": sha256(data).hexdigest(),
        "authored_source_sha256": ORIGIN_SHA,
        "bootable_image": False,
        "hardware_touched": False,
    }


def read_vintf(volume: Any) -> tuple[bytes, str] | None:
    """Read only the named ODM VINTF XML, at most 64 KiB."""
    try:
        inode = volume.inode_at(TARGET_XML)
    except FileNotFoundError:
        return None
    mode = int(getattr(inode.i_mode, "value", inode.i_mode))
    length = int(inode.i_size)
    require(stat.S_ISREG(mode) and 0 < length <= 65_536, "Unexpected VINTF length or type")
    with inode.open() as stream:
        data = stream.read(length)
    require(len(data) == length, "Incomplete VINTF read")
    return data, oct(stat.S_IMODE(mode))


def verify(run: Path) -> dict[str, Any]:
    """Compare a generated XML to the approved manual and factory B-base extents."""
    # These existing repository helpers read metadata and bounded extents, not
    # complete firmware files or protected partitions.
    helper_path = PROJECT / "src/system_recovery/build_stock_ui_subset.py"
    helper_spec = importlib.util.spec_from_file_location("stock_ui_reader", helper_path)
    require(helper_spec is not None and helper_spec.loader is not None, "Missing bounded readback helper")
    helper = importlib.util.module_from_spec(helper_spec)
    helper_spec.loader.exec_module(helper)
    sys.path.insert(0, str(PROJECT / "tests/package_validation"))
    from measure_readback_b_base import (
        DEFAULT_RECEIPT, EXPECTED_FILE_BYTES, LIVE_TYPE, READBACK,
        _choose, _read_json, _regular_path, _slots, inspect_stock_metadata,
    )

    check_directory(run)
    candidate_path = helper.regular(run / OUTPUT_NAME)
    require(candidate_path.stat().st_size == RELEASE_BYTES, "Candidate length mismatch")
    candidate = candidate_path.read_bytes()
    require(candidate == render_manifest(), "Candidate does not match authored input")

    ext4 = helper.load_ext4()
    base = PROJECT
    reference = _regular_path(base, READBACK)
    anchor = fingerprint(helper.regular(reference).lstat())
    require(anchor[2] == EXPECTED_FILE_BYTES, "Manual reference geometry changed")
    evidence = _read_json(DEFAULT_RECEIPT)["live"]
    require(evidence["evidence_type"] == LIVE_TYPE and evidence["active_slot"] == "_b",
            "Missing independent B receipt")
    sizes = _slots(evidence["partition_size_bytes"], "_b")
    require(sizes["odm_b"] == ODM_B_BYTES, "Unexpected odm_b length")

    with reference.open("rb", buffering=0) as stream:
        require(fingerprint(os.fstat(stream.fileno())) == anchor, "Manual reference changed")
        metadata = inspect_stock_metadata(stream, anchor[2])
        maps, _ = _choose(metadata, helper.B_TABLE_SHA, sizes)
        target = read_vintf(ext4.Volume(helper.ExtentView(stream, maps["odm_b"], ODM_B_BYTES)))
        require(fingerprint(os.fstat(stream.fileno())) == anchor, "Manual reference changed while reading")
    require(fingerprint(reference.lstat()) == anchor, "Manual reference path changed")
    require(target is not None and target == (candidate, "0o644"),
            "Candidate bytes or target file mode differ from the manual readback")

    factory = _regular_path(base, FACTORY_SUPER)
    anchor = fingerprint(helper.regular(factory).lstat())
    require(anchor[2] == EXPECTED_FILE_BYTES, "Unexpected factory reference size")
    with factory.open("rb", buffering=0) as stream:
        require(fingerprint(os.fstat(stream.fileno())) == anchor, "Factory reference changed")
        metadata = inspect_stock_metadata(stream, anchor[2])
        tables = [item for item in metadata["layouts_by_metadata_index"] if item["metadata_index"] == 1]
        require(len(tables) == 1 and tables[0]["primary_backup_identical"] and
                tables[0]["metadata_tables_sha256"] == FACTORY_TABLE_SHA, "Unexpected factory B metadata")
        rows = [item for item in tables[0]["logical_partitions"] if item["name"] == "odm_b"]
        require(len(rows) == 1 and 0 < rows[0]["bytes"] <= ODM_B_BYTES and rows[0]["extents"],
                "Unexpected factory ODM mapping")
        for extent in rows[0]["extents"]:
            require(extent["type"] == "linear" and extent["backing_device"] == "super",
                    "Unexpected factory ODM extent type")
            start = extent["physical_offset_bytes"]
            require(metadata["metadata_reserved_prefix_bytes"] <= start and
                    start + extent["bytes"] <= anchor[2], "Factory ODM extent outside data region")
        view = helper.ExtentView(stream, rows[0]["extents"], rows[0]["bytes"])
        stock = read_vintf(ext4.Volume(view))
        require(fingerprint(os.fstat(stream.fileno())) == anchor, "Factory reference changed while reading")
    require(fingerprint(factory.lstat()) == anchor, "Factory reference path changed")
    require(stock is None, "Unexpected factory XML: expected that exact path to be absent")

    return {
        "status": "ordinary_xml_matches_manual_readback",
        "scope": "ODM_B manual base, one file, not whole partition or merged runtime",
        "path": TARGET_XML,
        "bytes": len(candidate),
        "sha256": sha256(candidate).hexdigest(),
        "target_mode": target[1],
        "absent_from_pinned_factory_odm_b": True,
        "bootable_image": False,
        "hardware_touched": False,
    }


def main() -> int:
    """Run the source-only builder or separate read-only verifier."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("build", "verify"))
    parser.add_argument("--run-dir", type=Path, required=True, help="Fresh absolute directory for build output")
    args = parser.parse_args()
    run = args.run_dir
    try:
        require(run.is_absolute() and ".." not in run.parts, "Expected a normal absolute run directory")
        report = build(run) if args.operation == "build" else verify(run)
    except (OSError, ValueError, TypeError, AttributeError, ImportError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
