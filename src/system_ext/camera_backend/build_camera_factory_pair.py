"""Rebuild the two private SYSTEM_EXT camera members from locked factory images."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(HERE.parent / "camera_service"), str(ROOT / "tools"),
                str(ROOT / "toolchain/local/python-ext4")]
import build_camera_backend as backend
import build_camera_service as service
import generate_camera_factory_header as calibration
import generate_camera_head_pose_header as pose
from build_sources import validate_tag
from ext4 import Volume

BLOBS = ROOT / "inputs"
SOURCES = {
    "odm": ("quest_pro_v74/partitions/quest_odm.img", service.schedule.DONOR_SHA),
    "system": ("quest_pro_v74/partitions/quest_system.img", "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf"),
    "ext": ("quest_pro_v74/partitions/quest_system_ext.img", "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b"),
    "persist": ("device/vrx_1154/vrx_persist.img", "163d60cc37470d5d2a8969fd17f8e7a06a0fb9c74b48863a9e3f42d87ee49c5b"),
    "vndk": ("dependencies/android_12l_gsi/gsi_vndk_v30.apex", "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a"),
}
# Input identities in service_host in the original Build2 command receipt.
BUILD2_RECEIPT = "ccddb23e125579558ffc9abda474d1f2b5fa7de7f706d86286e5e6680b7e8adf"
CAMERA = "bb8aa96a892541990168866808c95fdd8aaa17930d2876501d6953283b6ada3f"
TRACKING = "32083a4105dbd6fd5fdb29aad997da9773c0756c7405b212085b2c822344cb29"
TARGETS = dict.fromkeys(("lib64/" + backend.TARGET, "bin/" + service.TARGET))


def run_root(tag: str) -> Path:
    """Keep only final private components and receipts in the ignored camera output directory."""
    validate_tag(tag)
    return ROOT / "out/camera" / ("stage-aaquest_camera_" + tag)


def create_private(directory: Path) -> None:
    """Create a fresh, protected owner-only directory before writing any data."""
    backend.local_unlinked(directory.parent)
    if directory.exists() or not directory.is_absolute() or not str(directory).isascii():
        raise ValueError("Choose a fresh local ASCII directory")
    host = shutil.which("pwsh.exe")
    if not host or not Path(host).is_absolute():
        raise ValueError("PowerShell 7 is required for local ACLs")
    script = r"""
$ErrorActionPreference = 'Stop'
$dir = [IO.DirectoryInfo]::new($env:VRX_FRESH_CAMERA)
if ($dir.Exists -or [IO.DriveInfo]::new($dir.Root.FullName).DriveType -ne 'Fixed') { exit 3 }
$owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
$acl.SetOwner($owner)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
    $owner, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
[IO.FileSystemAclExtensions]::Create($dir, $acl)
"""
    subprocess.run([host, "-NoProfile", "-NonInteractive", "-Command", script],
                   env=os.environ | {"VRX_FRESH_CAMERA": str(directory)},
                   capture_output=True, check=True, timeout=20)
    backend.owner_only(backend.local_unlinked(directory))


def headers(xml: bytes, config: bytes, mtime: int) -> tuple[bytes, bytes]:
    """Render only from the factory files pinned by the Build2 receipt."""
    if calibration.RECEIPT_SHA256 != BUILD2_RECEIPT or pose.RECEIPT_SHA256 != BUILD2_RECEIPT:
        raise ValueError("Unrecognized calibration generator")
    if hashlib.sha256(xml).hexdigest() != CAMERA or hashlib.sha256(config).hexdigest() != TRACKING:
        raise ValueError("Unexpected calibration inputs")
    tracking = json.loads(config)
    camera = calibration.render_header(xml, tracking, mtime)
    head = pose.render(tracking)
    if (len(camera), len(head)) != (2446, 501):
        raise ValueError("Unexpected factory header dimensions")
    return camera, head


def stage_headers(image: Path, work: Path) -> None:
    """Read the original manufacturing timestamp from the locked ext4 inode."""
    with image.open("rb") as stream:
        volume = Volume(stream)
        camera = volume.inode_at("/slam/device_calibration.xml")
        tracking = volume.inode_at("/slam/xr_device_config.json")
        primary, head = headers(camera.open().read(), tracking.open().read(), camera.i_mtime)
    for name, pin, data in ((calibration.HEADER_NAME, "generated_header.sha256", primary),
                            (pose.NAME, "generated_head_pose_header.sha256", head)):
        (work / name).write_bytes(data)
        (work / pin).write_bytes(hashlib.sha256(data).hexdigest().encode("ascii"))


def stage_links(inputs: dict[str, Path], dest: Path) -> None:
    """Materialize the original 9 SYSTEM, 1 SYSTEM_EXT and 4 VNDK link inputs."""
    dest.mkdir()
    pins = backend.load(HERE / "build2-ordinary-lock.json")["link_libs"]

    def extract(volume: Volume, name: str, prefix: str = "") -> None:
        data = volume.inode_at(prefix + "/lib64/" + name).open().read()
        if hashlib.sha256(data).hexdigest() != pins[name]:
            raise ValueError("Factory library mismatch: " + name)
        (dest / name).write_bytes(data)

    with inputs["system"].open("rb") as sys_file, inputs["ext"].open("rb") as ext_file:
        system, ext = Volume(sys_file), Volume(ext_file)
        for name in backend.STOCK_LIBS:
            if name == "vendor.oculus.hardware.sensors@1.0.so":
                extract(ext, name)
            else:
                extract(system, name, "/system")
    with ZipFile(inputs["vndk"]) as apex:
        vndk = Volume(io.BufferedReader(io.BytesIO(apex.read("apex_payload.img"))))
        for name in backend.GSI_LIBS:
            extract(vndk, name)


def locations(root: Path, tag: str) -> dict[str, Path]:
    validate_tag(tag)
    return {
        "lib64/" + backend.TARGET: root / ("backend-full-" + tag) / backend.TARGET,
        "bin/" + service.TARGET: root / ("service-" + tag) / service.TARGET,
    }


def build(tag: str) -> None:
    """Reuse both source recipes and publish only the matched pair."""
    dest = run_root(tag)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise FileExistsError("Camera run already exists")
    core = backend.core_module()
    images = {key: backend.verified(core.confined(BLOBS / name), pin) for key, (name, pin) in SOURCES.items()}
    with tempfile.TemporaryDirectory(prefix="aaquest_tmp_", dir=ROOT / "out/camera") as temp:
        work = Path(temp) / "private"
        create_private(work)
        links = work / "link"
        stage_headers(images["persist"], work)
        stage_links(images, links)
        candidates = locations(work, tag)
        lib, exe = candidates.values()
        backend.main(["--run-id", "full-" + tag, "--private-output-root", str(work),
                      "--factory-header", str(work / calibration.HEADER_NAME),
                      "--factory-header-pin-file", str(work / "generated_header.sha256")], fresh_links=links)
        rc = service.main(["--run-id", tag, "--private-root", str(work),
                           "--new-backend-receipt", str(lib.parent / "receipt.json")], fresh_links=links)
        if rc:
            raise ValueError("Camera service failed to rebuild")
        members = {name: backend.fmt(src, 3) for name, src in candidates.items()}
        linked = backend.load(exe.parent / "receipt.json")
        if (linked["service"] != members["bin/" + service.TARGET] or linked["service_link_exit"] != 0
                or linked["linked_backend_sha256"] != members["lib64/" + backend.TARGET]["sha256"]
                or linked["source_lock_sha256"] != backend.digest(HERE / "build2-ordinary-lock.json")):
            raise ValueError("Camera source build or link mismatch")
        create_private(dest)
        for name, path in locations(dest, tag).items():
            path.parent.mkdir()
            source = candidates[name]
            shutil.copyfile(source, path)
            shutil.copyfile(source.parent / "receipt.json", path.parent / "receipt.json")
            if backend.fmt(path, 3) != members[name]:
                raise ValueError("Publication mismatch")
    report = {
        "scope": "SYSTEM_EXT_B private camera pair only", "run": tag, "members": members,
        "inputs": {name: pin for name, pin in SOURCES.values()},
        "historical_receipt_sha256": BUILD2_RECEIPT,
        "readback_used_as_input": False, "device_operations": [],
        "historical_binary_used_as_build_input": False, "deployable": False,
        "sources": {s.relative_to(ROOT).as_posix(): backend.digest(s) for s in (
            Path(__file__), Path(backend.__file__), Path(service.__file__), Path(service.schedule.__file__),
            Path(calibration.__file__),
            Path(pose.__file__), HERE / "build2-ordinary-lock.json", HERE.parent / "controller-local-toolchain-lock.json",
        )},
    }
    with (dest / "receipt.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(f"Camera pair verified: {tag}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", required=True)
    args = parser.parse_args()
    build(args.run_name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
