"""Build one original VENDOR audio resource and optionally compare it offline."""
from __future__ import annotations

import argparse
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from typing import Any, BinaryIO
from xml.etree import ElementTree

PROJECT = Path(__file__).resolve().parents[3]
FACTORY_VENDOR = "inputs/blobs/vrx_1154/vrx_vendor_b.img"
MANUAL_SUPER = (
    "vrx_device_firmware_backup/vrx_to_quest_Readback/"
    "GeekFlashTool_Readback_20261218033102366/super.img"
)
MANUAL_TABLE_SHA = "b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb"
SUPER_SIZE = 6_442_450_944
VENDOR_SIZE = 874_868_736
FACTORY_VENDOR_SHA = "684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b"
# Pin the same read-only fsck executable and runtime DLLs as the original VENDOR lane.
E2FSCK_TOOL_PINS = {
    "e2fsck.exe": "aadfcfbb1f69e2e4af9980c566f718d34177acb4529a6ae29af4f2f01984f378",
    "cygblkid-1.dll": "876bff927ac5f50be592153599f2a24b3eac7d857ae208294580325aadcdf6a1",
    "cygcom_err-2.dll": "00ae02a58608150cd8769e63516107e48536405b39034c906740bdc2594fced5",
    "cyge2p-2.dll": "78ac95572cfc877698bb0b5387b01923bf6e5681b3c6bd8335bec1e54a595389",
    "cygext2fs-2.dll": "b958e08a0c03bb5c48905f2360e97bac82379ea038efc946490bc9d91bb34778",
    "cyggcc_s-seh-1.dll": "457fe25a2e7c489654d8f4b5ab384485a3f4acc86d9d00c3835dbae9072317a8",
    "cygiconv-2.dll": "ef60ac449ec718c1724bad21c9e0c9904659ada9644f3ac7ea8ad5d5b8d8140e",
    "cygintl-8.dll": "898d8279da22f88fad04ee2ed9a82572a6bc6b425893849bcb8ecac76148fe48",
    "cygss-2.dll": "ebffb56beb6059cb3970c288e157ada1168079e6825bf438c16a451f67051720",
    "cyguuid-1.dll": "9abd4a72f3144c9aa9d7b61bf4d57794859434067d93ac998eecf911bcfe6b47",
    "cygwin1.dll": "ed9d5379061e5de79c3375cc62246c2142ea1c97d94f4d16bfbea6fb1b7fc889",
}
VENDOR_EXTENT = {
    "logical_offset_bytes": 0,
    "bytes": VENDOR_SIZE,
    "type": "linear",
    "backing_device": "super",
    "physical_offset_bytes": 3_519_021_056,
}
RESOURCE = "/etc/default_volume_tables.xml"
NAME = "default_volume_tables.xml"
RESOURCE_BYTES = 5_133
RESOURCE_HASH = "74351f4549f191db2c51e3e05e74240d28817068147cfc3f0ef69bd933a6f951"


def require(condition: bool, message: str) -> None:
    """Fail before continuing from ambiguous input or an incomplete file."""
    if not condition:
        raise ValueError(message)


def path_check(path: Path, *, file: bool) -> Path:
    """Verify an absolute path and reject symlink and junction components."""
    require(path.is_absolute() and ".." not in path.parts, "Expected a normal absolute path")
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        reject_reparse = bool(getattr(info, "st_file_attributes", 0) & 0x400)
        kind = stat.S_ISREG if file and component == path else stat.S_ISDIR
        require(kind(info.st_mode) and not reject_reparse, f"Unexpected path type: {component}")
    return path


def fingerprint(info: os.stat_result) -> tuple[int, int, int, int]:
    """Pin the specific file identity and size for one operation."""
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def load_scoped_reader() -> Any:
    """Use the existing pinned and read-only ext4 loader."""
    helper = PROJECT / "src/system_recovery/build_stock_ui_subset.py"
    spec = importlib.util.spec_from_file_location("vendor_audio_bounded_reader", helper)
    require(spec is not None and spec.loader is not None, "Missing scoped reader")
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    return reader


def digest_file(stream: BinaryIO) -> str:
    """Hash a fixed input without retaining its contents."""
    stream.seek(0)
    digest = sha256()
    for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
        digest.update(chunk)
    stream.seek(0)
    return digest.hexdigest()


def check_original_filesystem(image: Path) -> None:
    """Check the approved toolchain and run e2fsck in read-only mode."""
    tools = path_check(PROJECT / "toolchain/local/ext4", file=False)
    for name, expected in E2FSCK_TOOL_PINS.items():
        tool = path_check(tools / name, file=True)
        with tool.open("rb") as stream:
            require(digest_file(stream) == expected, f"Tool pin mismatch: {name}")
    check = subprocess.run(
        [str(tools / "e2fsck.exe"), "-fn", str(image)], cwd=tools,
        stdin=subprocess.DEVNULL, capture_output=True, check=False, timeout=120,
    )
    require(check.returncode == 0, f"Read-only original filesystem check failed: {check.returncode}")


def read_exact_resource(volume: Any) -> tuple[bytes, int]:
    """Extract a single named regular audio XML with a fixed length."""
    inode = volume.inode_at(RESOURCE)
    mode = int(getattr(inode.i_mode, "value", inode.i_mode))
    require(stat.S_ISREG(mode) and int(inode.i_size) == RESOURCE_BYTES,
            "Unexpected resource size or type")
    with inode.open() as exact_content:
        data = exact_content.read(RESOURCE_BYTES)
    require(len(data) == RESOURCE_BYTES, "Unexpected short XML read")
    return data, stat.S_IMODE(mode)


def stock_resource() -> tuple[bytes, int]:
    """Read only the pinned original partition under the project; never a backup fallback."""
    image = path_check(PROJECT / FACTORY_VENDOR, file=True)
    anchor = fingerprint(image.lstat())
    require(anchor[2] == VENDOR_SIZE, "Unexpected original VENDOR_B partition size")
    with image.open("rb") as stream:
        require(fingerprint(os.fstat(stream.fileno())) == anchor, "Original VENDOR_B replaced before opening")
        require(digest_file(stream) == FACTORY_VENDOR_SHA, "Original VENDOR_B SHA-256 mismatch")
        check_original_filesystem(image)
        require(fingerprint(image.lstat()) == anchor and digest_file(stream) == FACTORY_VENDOR_SHA,
                "Original VENDOR_B changed during filesystem check")
        ext4 = load_scoped_reader().load_ext4()
        result = read_exact_resource(ext4.Volume(stream))
        require(fingerprint(os.fstat(stream.fileno())) == anchor, "Original VENDOR_B changed while reading")
    require(fingerprint(image.lstat()) == anchor, "Original VENDOR_B path changed after read")
    return result


def bounded_image_resource(image: Path, table_sha: str) -> tuple[bytes, int]:
    """Read one manual VENDOR_B XML for independent verification only."""
    reader = load_scoped_reader()
    sys.path.insert(0, str(PROJECT / "tests/vendor"))
    from partition_scope import inspect_stock_metadata

    ext4 = reader.load_ext4()
    image = path_check(image, file=True)
    anchor = fingerprint(image.lstat())
    require(anchor[2] == SUPER_SIZE, "Unexpected super file size")
    with image.open("rb", buffering=0) as stream:
        require(fingerprint(os.fstat(stream.fileno())) == anchor, "Image changed before opening")
        metadata = inspect_stock_metadata(stream, anchor[2])
        rows = [row for row in metadata["layouts_by_metadata_index"] if row["metadata_index"] == 1]
        require(len(rows) == 1 and rows[0]["primary_backup_identical"] and
                rows[0]["metadata_tables_sha256"] == table_sha, "Unrecognized pinned B layout")
        matched = [row for row in rows[0]["logical_partitions"] if row["name"] == "vendor_b"]
        require(len(matched) == 1 and matched[0]["bytes"] == VENDOR_SIZE and
                matched[0]["extents"] == [VENDOR_EXTENT], "Unexpected VENDOR_B extents")
        start = VENDOR_EXTENT["physical_offset_bytes"]
        require(metadata["metadata_reserved_prefix_bytes"] <= start and start + VENDOR_SIZE <= anchor[2],
                "VENDOR_B outside the checked data region")
        volume = ext4.Volume(reader.ExtentView(stream, [VENDOR_EXTENT], VENDOR_SIZE))
        result = read_exact_resource(volume)
        require(fingerprint(os.fstat(stream.fileno())) == anchor, "Image changed during read")
    require(fingerprint(image.lstat()) == anchor, "Image path changed after read")
    return result


def validate_resource(data: bytes) -> None:
    """Pin the stock content and confirm its ordinary audio XML shape."""
    require(len(data) == RESOURCE_BYTES and sha256(data).hexdigest() == RESOURCE_HASH,
            "Resource differs from the pinned VRX 1154 XML")
    root = ElementTree.fromstring(data)
    require(root.tag == "volumes" and len(root) == 15, "Unexpected audio volume table shape")


def build(run_dir: Path) -> dict[str, Any]:
    """Produce one unchanged-stock XML without examining the manual snapshot."""
    path_check(run_dir.parent, file=False)
    factory_xml, factory_mode = stock_resource()
    validate_resource(factory_xml)
    require(factory_mode == 0o644, "Unexpected factory file mode")
    try:
        run_dir.mkdir(exist_ok=False)
    except FileExistsError as exc:
        raise ValueError("Run directory already exists") from exc
    target = run_dir / NAME
    with target.open("xb") as output:
        require(output.write(factory_xml) == RESOURCE_BYTES, "Incomplete XML write")
    return {
        "status": "stock_only_vendor_audio_xml_built",
        "artifact": str(target),
        "bytes": RESOURCE_BYTES,
        "sha256": RESOURCE_HASH,
        "original_partition": FACTORY_VENDOR,
        "original_partition_sha256": FACTORY_VENDOR_SHA,
        "read_only_e2fsck_exit": 0,
        "external_super_opened": False,
        "flashable": False,
        "full_vendor_matches": False,
        "manual_readback_used": False,
        "device_touched": False,
    }


def verify(run_dir: Path) -> dict[str, Any]:
    """Independently compare the built XML to its B-base manual readback location."""
    target = path_check(run_dir / NAME, file=True)
    require(target.stat().st_size == RESOURCE_BYTES, "Unexpected candidate size")
    candidate = target.read_bytes()
    validate_resource(candidate)
    reference, mode = bounded_image_resource(PROJECT.parents[2] / MANUAL_SUPER, MANUAL_TABLE_SHA)
    require(reference == candidate and mode == 0o644,
            "Candidate or target mode differs from the manual VENDOR_B file")
    return {
        "status": "exact_vendor_audio_xml_match",
        "target": "vendor_b:" + RESOURCE,
        "bytes": len(candidate),
        "sha256": RESOURCE_HASH,
        "target_mode": oct(mode),
        "comparison_only_manual_snapshot": True,
        "flashable": False,
        "full_vendor_matches": False,
        "device_touched": False,
    }


def main() -> int:
    """Dispatch the source-only builder or the read-only comparison."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("build", "verify"))
    parser.add_argument("--run-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(args.run_dir.is_absolute() and ".." not in args.run_dir.parts, "Expected an absolute run directory")
        result = build(args.run_dir) if args.operation == "build" else verify(args.run_dir)
    except (OSError, ValueError, TypeError, AttributeError, ImportError, KeyError,
            ElementTree.ParseError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
