"""Build a non-flashable archive of nine stock VRX multimedia assets."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
from typing import Any, BinaryIO

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tests/vendor"), str(ROOT / "toolchain/local/python-ext4")]
from ext4 import Volume
from ext4.inode import File
from vendor_recovery_delta import LENGTH, STOCK_SHA, digest_stream, fingerprint, require

STOCK = ROOT / "inputs/blobs/vrx_1154/vrx_vendor_b.img"
ARCHIVE_NAME = "vendor_multimedia_original_only.tar"
ARCHIVE_SHA = "0f572ad8d5e67e01cc1b990ab534f825636b6718a3e65ca6533334d9917ded94"
PATHS = tuple(sorted((
    "etc/audio_policy_configuration.xml",
    "etc/audio_policy_volumes.xml",
    "etc/media_codecs_google_audio.xml",
    "etc/media_codecs_google_video.xml",
    "etc/media_codecs_kona_vendor.xml",
    "lib/libdisplayconfig.qti.so",
    "lib/libaudioalsa.so",
    "lib64/libdisplayconfig.qti.so",
    "lib64/libaudioalsa.so",
)))


def checked_local_file(path: Path) -> Path:
    """Reject symlinks and junctions while validating local read-only inputs."""
    normalized = Path(os.path.abspath(path))
    for item in (*reversed(normalized.parents), normalized):
        info = item.lstat()
        require(
            not getattr(info, "st_file_attributes", 0) & 0x400 and not stat.S_ISLNK(info.st_mode),
            f"Reference path cannot use links: {item}",
        )
        kind = stat.S_ISREG if item == normalized else stat.S_ISDIR
        require(kind(info.st_mode), f"Unexpected file type: {item}")
    return normalized


def describe(volume: Volume, name: str) -> tuple[File, dict[str, Any]]:
    """Restrict extraction to exact non-sensitive regular paths and metadata."""
    require(name in PATHS, "Not a reviewed multimedia asset")
    inode = volume.inode_at("/" + name)
    require(isinstance(inode, File) and 0 < inode.i_size <= 5_000_000, f"Invalid asset: {name}")
    metadata = {
        key: int(getattr(inode, key)) for key in (
            "i_uid", "i_gid", "i_size", "i_atime", "i_ctime", "i_mtime", "i_crtime",
            "i_atime_extra", "i_ctime_extra", "i_mtime_extra", "i_crtime_extra",
            "i_links_count", "i_blocks_lo", "i_no",
        )
    }
    metadata["mode"] = int.from_bytes(inode.i_mode, "little")
    metadata["extents"] = [
        (extent.ee_block, extent.ee_start, extent.len, extent.is_initialized)
        for extent in inode.extents
    ]
    return inode, metadata


def pack(stream: BinaryIO, archive_path: Path) -> None:
    """Produce deterministic original-only content; no reference plumbing."""
    stream.seek(0)
    volume = Volume(stream)
    with tarfile.open(archive_path, "x:", format=tarfile.USTAR_FORMAT) as archive:
        for name in PATHS:
            inode, metadata = describe(volume, name)
            item = tarfile.TarInfo(name)
            item.mode = stat.S_IMODE(metadata["mode"])
            item.size = metadata["i_size"]
            item.uid = metadata["i_uid"]
            item.gid = metadata["i_gid"]
            item.mtime = metadata["i_mtime"]
            archive.addfile(item, inode.open())


def main() -> int:
    """Build once into a new temporary directory and record the resulting hash."""
    stock_path = checked_local_file(STOCK)
    before = fingerprint(stock_path)
    require(before[2] == LENGTH, "Unexpected original VRX VENDOR size")
    out = Path(tempfile.mkdtemp(prefix="vrx-vendor-multimedia-build-"))
    archive_path = out / ARCHIVE_NAME
    with stock_path.open("rb") as stock:
        require(digest_stream(stock) == STOCK_SHA, "Incorrect original VRX 1154 VENDOR")
        pack(stock, archive_path)
    require(fingerprint(stock_path) == before, "Original input changed")
    with archive_path.open("rb") as archive:
        result_hash = digest_stream(archive)
    require(result_hash == ARCHIVE_SHA, "Stock multimedia bytes no longer match verified build")
    result = {
        "status": "stock_only_vendor_multimedia_built",
        "file_count": len(PATHS),
        "archive": str(archive_path),
        "archive_sha256": result_hash,
        "original_vendor_sha256": STOCK_SHA,
        "flashable": False,
        "full_vendor": False,
    }
    receipt = json.dumps(result, indent=2) + "\n"
    (out / "result.json").write_text(receipt, encoding="utf-8")
    print(receipt, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
