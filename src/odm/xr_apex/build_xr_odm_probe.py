"""Add the signed Quest v74 OpenXR runtime to a copy of the VRX ODM image."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from zipfile import ZipFile

from audit_boot import Directory, File, Volume, file_bytes, inode_at, list_dir
from build_boot_probe import install_commands, metadata, run
from ext4 import SymbolicLink
from stage_xr_inputs import HERE, copy_extent, protobuf, sha256


IMAGE_BYTES = 64 * 1024**2
APEX = "/apex/com.meta.xr.apex"
APEX_SHA256 = "ea82574d4cfc4cf1c50c941f6ea5ec06a59c115e32f23c24e7fc5595fa667056"
APEX_VERSION = 707792455
PERMISSIONS = "/etc/permissions/privapp-permissions-com.meta.xr.xml"
VRDEVICE_CONFIG = "/etc/thread_priority.cfg"
DIRECTORIES = ("/apex", "/etc/permissions", "/etc/openxr", "/etc/openxr/1")
LINKS = {
    f"/etc/openxr/1/active_runtime.{abi}.json": f"/apex/com.meta.xr/active_runtime.{abi}.json"
    for abi in ("aarch64", "armv7a-vfp")
}


def _tree(volume: Volume, directory: str = "/") -> dict[str, object]:
    """Inventory every path, content and attribute in the tiny ODM filesystem."""
    result = {directory: ("directory", metadata(volume.inode_at(directory)))}
    for name in list_dir(volume, directory):
        path = f"{directory.rstrip('/')}/{name}"
        node = volume.inode_at(path)
        if isinstance(node, Directory):
            result.update(_tree(volume, path))
        elif isinstance(node, SymbolicLink):
            result[path] = ("symlink", metadata(node), node.readlink())
        elif isinstance(node, File):
            result[path] = ("file", metadata(node), hashlib.sha256(file_bytes(volume, path)).hexdigest())
        else:
            raise ValueError(f"Unexpected ODM inode at {path}")
    return result


def _metadata_commands(batch: list[str], output: Path, path: str, attrs: tuple) -> None:
    """Preserve donor metadata on a copied directory or link."""
    uid, gid, mode, xattrs = attrs
    batch.extend([
        f"set_inode_field {path} uid {uid}",
        f"set_inode_field {path} gid {gid}",
        f"set_inode_field {path} mode 0{mode:o}",
    ])
    if set(xattrs) != {"security.selinux"}:
        raise ValueError(f"Unexpected xattrs for {path}")
    sidecar = output / (path.strip("/").replace("/", "_") + ".security.selinux")
    sidecar.write_bytes(xattrs["security.selinux"])
    batch.append(f"ea_set -f {sidecar.name} {path} security.selinux")


def _install_runtime(donor: Volume, output: Path, image: Path, files: tuple[str, ...]) -> dict[str, object]:
    expected = {}
    batch = []
    for path in DIRECTORIES:
        attrs = metadata(donor.inode_at(path))
        expected[path] = ("directory", attrs)
        batch.append(f"mkdir {path}")
        _metadata_commands(batch, output, path, attrs)

    for path in files:
        contents = file_bytes(donor, path)
        digest = hashlib.sha256(contents).hexdigest()
        if path == APEX and digest != APEX_SHA256:
            raise ValueError("Unexpected Meta XR APEX hash")
        attrs = metadata(donor.inode_at(path))
        expected[path] = ("file", attrs, digest)
        source = output / Path(path).name
        source.write_bytes(contents)
        install_commands(batch, source, path, attrs)
        if path == APEX:
            with ZipFile(source) as apex:
                fields = protobuf(apex.read("apex_manifest.pb"))
                if fields[1] != [b"com.meta.xr"] or fields[2] != [APEX_VERSION]:
                    raise ValueError("Unexpected Meta XR APEX name or version")

    for path, target in LINKS.items():
        node = donor.inode_at(path)
        link = target.encode("ascii")
        if not isinstance(node, SymbolicLink) or node.readlink() != link:
            raise ValueError(f"Unexpected Quest runtime link at {path}")
        attrs = metadata(node)
        expected[path] = ("symlink", attrs, link)
        batch.append(f"symlink {path} {target}")
        _metadata_commands(batch, output, path, attrs)

    script = output / "debugfs.txt"
    script.write_text("\n".join(batch) + "\n", encoding="ascii")
    run(HERE / "toolchain" / "debugfs.exe", output, "-w", "-f", script.name, image.name)
    return expected


def recreate_filesystem(stock: Volume, baseline: dict[str, object], output: Path, image: Path,
                        size: int, *options: str) -> None:
    """Recreate an ext4 volume and install its original entries with metadata."""
    tools = Path(__file__).resolve().parents[3] / "toolchain" / "local" / "ext4"
    run(tools / "mke2fs.exe", output, "-t", "ext4", "-b", "4096", "-I", "256",
        "-N", "256", "-m", "0", "-U", str(stock.uuid), *options,
        "-O", "^has_journal,^64bit,^metadata_csum", image.name, str(size // 4096))
    batch = []
    for path, (kind, attrs, *_) in baseline.items():
        if kind == "directory":
            if path not in ("/", "/lost+found"):
                batch.append(f"mkdir {path}")
            _metadata_commands(batch, output, path, attrs)
    for path, (kind, attrs, *_) in baseline.items():
        if kind == "file":
            source = output / ("stock_" + path.strip("/").replace("/", "_"))
            source.write_bytes(file_bytes(stock, path))
            install_commands(batch, source, path, attrs)
        elif kind != "directory":
            raise ValueError(f"Unexpected stock ODM entry at {path}")
    script = output / "restore_stock_entries.txt"
    script.write_text("\n".join(batch) + "\n", encoding="ascii")
    run(tools / "debugfs.exe", output, "-w", "-f", script.name, image.name)


def main() -> None:
    """Build and verify a local ODM candidate and record the stock rollback image."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--vrdevice-config", action="store_true", help="Include the donor thread policy for vrdevice")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(HERE) or output.exists():
        parser.error("Specify a new output directory under the ROM project")

    inputs = HERE / "inputs"
    records = json.loads((inputs / "inputs.json").read_text(encoding="utf-8"))
    if records["slot_metadata"] != 1:
        raise ValueError("Expected the slot B backup")
    stock = records["vrx"]["odm"]
    donor = records["quest"]["odm"]
    stock_image = inputs / stock["image"]
    donor_image = inputs / donor["image"]
    files = (APEX, PERMISSIONS)
    if args.vrdevice_config:
        files += (VRDEVICE_CONFIG,)
    for path, record in ((stock_image, stock), (donor_image, donor)):
        if path.stat().st_size != record["bytes"] or sha256(path) != record["sha256"]:
            raise ValueError(f"Input image hash or size mismatch: {path}")

    output.mkdir()
    image = output / "odm.img"
    with stock_image.open("rb") as source:
        volume = Volume(source)
        baseline = _tree(volume)
        if any(inode_at(volume, path) is not None for path in (*DIRECTORIES, *files, *LINKS)):
            raise ValueError("Unexpected collision with VRX ODM files")
        if args.vrdevice_config:
            recreate_filesystem(volume, baseline, output, image, IMAGE_BYTES, "-L", "odm", "-M", "/odm")
        else:
            # The original AVB footer describes only the stock filesystem.
            filesystem_size = volume.superblock.s_blocks_count_lo * volume.block_size
            if not 0 < filesystem_size <= stock["bytes"] < IMAGE_BYTES:
                raise ValueError("Unexpected original ODM filesystem size")
            with image.open("xb") as target:
                copy_extent(source, target, 0, filesystem_size)
            tools = HERE / "toolchain"
            unshare = subprocess.run([str(tools / "e2fsck.exe"), "-fy", "-E", "unshare_blocks", image.name],
                                     cwd=output, check=False)
            if unshare.returncode not in (0, 1):
                unshare.check_returncode()
            with image.open("r+b") as target:
                target.truncate(IMAGE_BYTES)
            run(tools / "resize2fs.exe", output, image.name)
    with donor_image.open("rb") as source:
        additions = _install_runtime(Volume(source), output, image, files)
    run(HERE / "toolchain" / "e2fsck.exe", output, "-fn", image.name)

    with image.open("rb") as target:
        volume = Volume(target)
        inventory = _tree(volume)
        if inventory != baseline | additions:
            raise ValueError("ODM inventory, contents, links or attributes changed unexpectedly")
    if image.stat().st_size != IMAGE_BYTES:
        raise ValueError("Unexpected ODM image size")

    report = {
        "status": "local_xr_runtime_discovery_probe",
        "partition": "odm_b",
        "image": image.name,
        "bytes": IMAGE_BYTES,
        "sha256": sha256(image),
        "donor_odm_sha256": donor["sha256"],
        "apex_version": APEX_VERSION,
        "apex_sha256": APEX_SHA256,
        "added_paths": list(additions),
        "rollback_image": str(stock_image.relative_to(HERE)),
        "rollback_bytes": stock["bytes"],
        "rollback_sha256": stock["sha256"],
        "test_baseline": "v4 userspace with CAC disabled; only odm_b is under test",
        "pending": ["APEX activation", "VrDriver registration", "ShellEnv runtime negotiation and xrCreateInstance"],
    }
    if args.vrdevice_config:
        previous = HERE / "probe_usb_v6_xr"
        previous_report = json.loads((previous / "build.json").read_text(encoding="utf-8"))
        previous_image = previous / previous_report["image"]
        if previous_image.stat().st_size != IMAGE_BYTES or sha256(previous_image) != previous_report["sha256"]:
            raise ValueError("Previous ODM probe hash or size mismatch")
        with previous_image.open("rb") as source:
            if inventory != _tree(Volume(source)) | {VRDEVICE_CONFIG: additions[VRDEVICE_CONFIG]}:
                raise ValueError("Thread policy probe has unexpected differences from v6")
        report.update({
            "status": "local_vrdevice_config_probe",
            "test_baseline": "v6 ODM with signed Meta APEX; sole content change is the donor thread policy",
            "previous_image": str(previous_image.relative_to(HERE)),
            "previous_sha256": previous_report["sha256"],
            "thread_policy_sha256": additions[VRDEVICE_CONFIG][2],
            "pending": ["vrdevice registration", "device type lookup", "ShellEnv xrCreateSession"],
        })
    (output / "build.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
