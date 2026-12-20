"""Compare Android build and ADB identities without mounting images or contacting a device."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests/vendor"), str(ROOT / "toolchain/local/python-ext4")]
from check_vendor_partition_scope import inspect_stock_metadata
from ext4 import Volume

KEYS = ("ro.build.type", "ro.build.version.sdk", "ro.build.version.security_patch",
        "ro.debuggable", "ro.secure", "ro.adb.secure", "ro.apex.updatable")
FILES = ("bin/init", "etc/init/hw/init.usb.rc", "etc/init/hw/init.usb.configfs.rc",
         "etc/selinux/plat_sepolicy.cil")


def identity(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def properties(data):
    pairs = dict(line.split("=", 1) for line in data.decode().splitlines()
                 if "=" in line and not line.startswith("#"))
    return {k: pairs.get(k) for k in KEYS}


def system_offset(metadata):
    offsets = set()
    for layout in metadata["layouts_by_metadata_index"]:
        parts = [p for p in layout["logical_partitions"]
                 if p["name"] == "system_a" and p["bytes"]]
        if len(parts) != 1 or len(parts[0]["extents"]) != 1:
            raise ValueError("Expected one contiguous S1188 system_a")
        extent = parts[0]["extents"][0]
        if extent["type"] != "linear":
            raise ValueError("Expected linear system_a")
        offsets.add((extent["physical_offset_bytes"], extent["bytes"]))
    if len(offsets) != 1:
        raise ValueError("Inconsistent system_a metadata")
    return offsets.pop()[0]


def inspect(volume):
    def read(name):
        with volume.inode_at("/system/" + name).open() as stream:
            return stream.read()

    report = {"build_prop": properties(read("build.prop")),
              "files": {p: identity(read(p)) for p in FILES}}
    base = "apex/com.android.adbd"
    try:
        archive = read(base + ".apex")
    except FileNotFoundError:
        report["layout"] = "flattened"
        binary = read(base + "/bin/adbd")
    else:
        report["layout"] = "packaged"
        report["apex"] = identity(archive)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            if z.getinfo("apex_payload.img").file_size > 64 << 20:
                raise ValueError("Unexpected ADB APEX size")
            with io.BufferedReader(io.BytesIO(z.read("apex_payload.img"))) as payload:
                with Volume(payload).inode_at("/bin/adbd").open() as stream:
                    binary = stream.read()
    report["adbd"] = identity(binary)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system", required=True, type=Path)
    parser.add_argument("--reference-super", type=Path, default=ROOT /
                        "inputs/vrx_1188/partitions/super.img")
    args = parser.parse_args()
    with args.reference_super.open("rb") as source, args.system.open("rb") as candidate:
        metadata = inspect_stock_metadata(source, args.reference_super.stat().st_size)
        reference = inspect(Volume(source, offset=system_offset(metadata)))
        current = inspect(Volume(candidate))
    print(json.dumps({"s1188": reference, "candidate": current,
                      "runtime_root_verified": False}, indent=2))


if __name__ == "__main__":
    main()
