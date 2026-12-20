"""Verify stock VRX camera dependency provenance without extracting files or loading libraries."""
from __future__ import annotations

import hashlib
import json
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
CHUNK = 4 * 1024 * 1024
FILES = (
    (
        "system", "5a7d402029fe99a871ddb17dc43423f51f40f82b8160cd97c58ffbf253cb64ab",
        "/system/app/SnapdragonSpacesServices/lib/arm64/libqxrcamclient.so", 323296,
        "f35442aa8725c45e91cf455a97d1ae4dc51c120e0696a5eb44624643cb014336",
    ),
    (
        "vendor", "684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b",
        "/lib64/libqvrcamera_client.qti.so", 351776,
        "6e30ef6f0505f5db12a7d28cc8baf715c618d27eb9e2a8ac2d878ad24e06ebf7",
    ),
)


def regular_path(relative: str) -> Path:
    path = ROOT
    for part in relative.split("/"):
        path = path / part
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Linked dependency is not permitted: {relative}")
    if not path.is_file():
        raise ValueError(f"Dependency is not a regular file: {relative}")
    return path


def verify_stock_dependencies() -> dict:
    sys.path.insert(0, str(ROOT / "toolchain" / "local" / "python-ext4"))
    from ext4 import File, Volume

    rows = []
    for image, image_sha, name, size, file_sha in FILES:
        path = regular_path(f"inputs/vrx_1154/partitions/vrx_{image}_b.img")
        with path.open("rb") as source:
            digest = hashlib.sha256()
            while chunk := source.read(CHUNK):
                digest.update(chunk)
            if digest.hexdigest() != image_sha:
                raise ValueError(f"Original {image} digest mismatch")
            source.seek(0)
            entry = Volume(source).inode_at(name)
            if not isinstance(entry, File):
                raise ValueError(f"Not a regular ext4 entry: {name}")
            with entry.open("rb") as stream:
                data = stream.read(size + 1)
            if len(data) != size or hashlib.sha256(data).hexdigest() != file_sha:
                raise ValueError(f"Original {image} component digest/size mismatch")
        rows.append({"partition": image, "image_sha256": image_sha, "stock_path": name,
                     "bytes": size, "sha256": file_sha})
    return {"status": "stock_camera_dependencies_verified", "runtime_verified": False,
            "full_build_verified": False, "components": rows}


if __name__ == "__main__":
    try:
        print(json.dumps(verify_stock_dependencies(), indent=2))
    except (OSError, ValueError, ImportError) as error:
        print(json.dumps({"status": "stock_camera_provenance_failed", "error": str(error),
                          "runtime_verified": False, "full_build_verified": False}))
        raise SystemExit(1)
