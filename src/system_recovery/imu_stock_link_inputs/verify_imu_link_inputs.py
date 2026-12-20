"""Verify four ordinary IMU link inputs against locked original Quest v74 images."""
from __future__ import annotations

import argparse
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys

SOURCE = Path(__file__).resolve().parent
PROJECT = SOURCE.parents[2]
READER_HELPER = SOURCE.parent / "build_stock_ui_subset.py"
HELPER_SHA256 = "7d8b4850190f9d7200832105e06dc911ecf746da8d503610ef0a92fb627854cf"
DONOR_ROOT = PROJECT / "inputs/quest_pro_v74/partitions"
DONORS = {
    "quest_system.img": (
        1_178_271_744, "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf",
        {
            "/system/lib64/libfmq.so":
                (15_160, "bcc5b746a3dab7c7acb049143e2f5d20a8fb4e326d0a4da2d75e259429a9570c"),
            "/system/lib64/libbinder_ndk.so":
                (85_696, "2b3e5ea752315832575fe50ca4293c22fc866c08b516821888a58351522dc2e7"),
            "/system/lib64/liblog.so":
                (62_272, "9c79abbe94c7ed4813d9b159cf33bd0a542285fdbd8c6af2baf21d74f83202f3"),
        },
    ),
    "quest_system_ext.img": (
        1_357_778_944, "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b",
        {
            "/lib64/vendor.oculus.hardware.sensors@1.0.so":
                (1_518_424, "d1d978c27983cf98240554e27acb94a81cf833f434e7be73c8ea70054f0a9265"),
        },
    ),
}


def require(condition: bool, message: str) -> None:
    """Stop on any unexpected path, byte count or digest."""
    if not condition:
        raise ValueError(message)


def file_identity(item: os.stat_result) -> tuple[int, int, int, int]:
    """Record the host file's identity, size and modification time."""
    return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns


def read_helper():
    """Load the reviewed ext4 reader helper without writing bytecode."""
    for path in (READER_HELPER, READER_HELPER.parent, PROJECT / "src", PROJECT):
        entry = path.lstat()
        require(not path.is_symlink() and not getattr(entry, "st_file_attributes", 0) & 0x400,
                "Unexpected helper reparse point")
    require(READER_HELPER.is_file(), "Reader helper is not a regular file")
    source = READER_HELPER.read_bytes().replace(b"\r\n", b"\n")
    require(sha256(source).hexdigest() == HELPER_SHA256, "Reviewed ext4 helper digest changed")
    spec = importlib.util.spec_from_file_location("reviewed_stock_ui_reader", READER_HELPER)
    require(spec is not None and spec.loader is not None, "Cannot load pinned ext4 helper")
    helper = importlib.util.module_from_spec(spec)
    # Run the exact verified bytes, not a second independent open of the module.
    exec(compile(source, str(READER_HELPER), "exec"), helper.__dict__)
    return helper


def verify() -> dict:
    """Check the two pinned images and four allowlisted library files; emit only facts."""
    sys.dont_write_bytecode = True
    helper = read_helper()
    ext4 = helper.load_ext4()
    images = {}
    library_rows = {}
    for filename, (expected_size, expected_sha, entries) in DONORS.items():
        image = helper.regular(DONOR_ROOT / filename)
        disk_identity = file_identity(image.lstat())
        require(disk_identity[2] == expected_size, f"Wrong original donor size: {filename}")
        with image.open("rb") as host_file:
            require(file_identity(os.fstat(host_file.fileno())) == disk_identity, f"Donor changed at open: {filename}")
            require(helper.sha_stream(host_file) == expected_sha, f"Wrong original donor SHA-256: {filename}")
            host_file.seek(0)
            volume = ext4.Volume(host_file)
            for name, (expected_file_size, expected_file_sha) in entries.items():
                inode = volume.inode_at(name)
                mode = int(getattr(inode.i_mode, "value", inode.i_mode))
                require(stat.S_ISREG(mode) and int(inode.i_size) == expected_file_size,
                        f"Unexpected donor file type or size: {name}")
                with inode.open() as content:
                    digest = helper.sha_stream(content)
                require(digest == expected_file_sha, f"Unexpected stock library digest: {name}")
                library_rows[name] = {"bytes": expected_file_size, "sha256": digest, "original_image": filename}
            require(file_identity(os.fstat(host_file.fileno())) == disk_identity, f"Donor changed in use: {filename}")
        require(file_identity(helper.regular(image).lstat()) == disk_identity, f"Donor path changed: {filename}")
        images[filename] = {"bytes": expected_size, "sha256": expected_sha}
    return {
        "status": "four_original_imu_link_inputs_verified",
        "scope": "source_provenance_only",
        "original_donor_images": images,
        "verified_libraries": library_rows,
        "current_imu_runtime_source_available": False,
        "compiled_or_rebuilt_runtime": False,
        "readback_opened": False,
        "historical_build_artifact_input": False,
        "extraction_outputs_created": False,
        "hardware_access": False,
    }


def main() -> None:
    """Print a JSON receipt to stdout; no project changes are made by the verifier."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    print(json.dumps(verify(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
