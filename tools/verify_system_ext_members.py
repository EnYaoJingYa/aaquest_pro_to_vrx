"""Verify two fresh SYSTEM_EXT member builds and optionally audit an authenticated manual B base."""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src/system_ext"
OUT = ROOT / "out"
sys.path[:0] = [str(ROOT / "tools")] + [
    str(SRC / p) for p in ("config", "native_services", "tracking", "xrcb_overlay", "camera_backend",
                          "pose_gateway")
]
import build_system_ext_config
import build_system_ext_native
import build_system_ext_tracking
import build_xrcb_overlay
from audit_system_trees import READBACK, reference, require
from build_sources import validate_tag

LANES = {
    "system-ext-native": build_system_ext_native.OUTPUTS,
    "system-ext-tracking": build_system_ext_tracking.TARGETS,
    "system-ext-config": build_system_ext_config.PINS,
    "system-ext-xrcb": build_xrcb_overlay.PINS,
}
POSE = "app/VrxControllerPairing/VrxControllerPairing.apk"


SERVICE_LANES = {
    "system-ext-native": build_system_ext_native,
    "system-ext-tracking": build_system_ext_tracking,
}
SERVICE_OUTPUTS = {path for lane in SERVICE_LANES for path, pin in LANES[lane].items() if pin is None}


def check_run(root: Path, registry: dict) -> dict[str, Path]:
    """Check the entire declared member set, not just paths offered by a receipt."""
    results = {}
    for lane, pins in registry.items():
        folder = root / lane
        receipt = json.loads((folder / "receipt.json").read_text("utf-8"))
        require(receipt["members"].keys() == pins.keys(), f"Unexpected inventory: {lane}")
        if lane in SERVICE_LANES:
            require(receipt.get("sources") == SERVICE_LANES[lane].source_hashes(),
                    f"Service source changed since compilation: {lane}")
        for name, pin in pins.items():
            require(name not in results, f"Duplicate member: {name}")
            path = folder / name
            require(path.resolve(strict=True) == path and path.is_file(), f"Unexpected link: {name}")
            data = path.read_bytes()
            identity = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
            require(identity == receipt["members"][name], f"Receipt mismatch: {name}")
            if pin is None:
                require(lane in SERVICE_LANES and name in SERVICE_OUTPUTS, f"Unbound member: {name}")
                build_system_ext_native.verify_service_elf(name, data)
            else:
                require(identity["sha256"] == pin, f"Source pin mismatch: {name}")
            results[name] = path
    return results


def earlier(tag: str) -> dict[str, Path]:
    """Locate the eight existing non-private independent source outputs for comparison."""
    validate_tag(tag)
    run = OUT / "source_build" / tag
    imu = OUT / "system_recovery/imu"
    return {
        "etc/init/vrx-meta-camera-service.rc": run / "camera-init-rc/vrx-meta-camera-service.rc",
        "etc/vrx-meta-camera.profile": run / "camera-profile/vrx-meta-camera.profile",
        "lib64/libmrengine.so": run / "mrengine/libmrengine.so",
        "etc/vintf/manifest.xml": run / "system-ext-vintf/manifest.xml",
        "bin/vrx-controller-scaffold": OUT / f"system_ext/controller-aligned-{tag}/vrx-controller-scaffold",
        "lib64/libvrx_meta_imu.so": imu / f"lib-{tag}/libvrx_meta_imu.so",
        "bin/vrx-meta-imu-service": imu / f"service-{tag}/vrx-meta-imu-service",
        "etc/init/vrx-meta-imu-service.rc": OUT / f"system_recovery/imu_service_rc/rc-{tag}/vrx-meta-imu-service.rc",
    }


def private_camera(tag: str) -> dict[str, Path]:
    """Validate the two same-run source receipts and owner-only files before comparison."""
    import build_camera_factory_pair as pair
    import validate_system_ext_b_staging as staging

    from build_sources import camera_destination
    root = camera_destination(tag)
    if not root.exists():
        # Standalone camera recipe callers may still supply the protected staging directory.
        root = pair.run_root(tag)
    validate_tag(tag)
    root = staging._private_normal_path(root, True)
    receipt = staging._private_normal_path(root / "receipt.json", False)
    paths = pair.locations(root, tag)
    protected = [receipt]
    for path in paths.values():
        protected.extend((staging._private_normal_path(path.parent, True),
                          staging._private_normal_path(path.parent / "receipt.json", False),
                          staging._private_normal_path(path, False)))
    staging._owner_acl(root, protected)
    data = json.loads(receipt.read_text("utf-8"))
    require(data["run"] == tag and data["historical_receipt_sha256"] == pair.BUILD2_RECEIPT
            and data["inputs"] == {n: pin for n, pin in pair.SOURCES.values()}
            and data["readback_used_as_input"] is False and data["historical_binary_used_as_build_input"] is False
            and data["device_operations"] == [], "Invalid camera input record")
    require(data["members"] == {p: pair.backend.fmt(path, 3) for p, path in paths.items()},
            "Unexpected private members")
    lib, exe = paths.values()
    require(pair.service.fresh_backend(pair.backend, root, lib.with_name("receipt.json")) == lib,
            "Invalid camera backend link")
    build = pair.backend.load(lib.with_name("receipt.json"))
    linked = pair.backend.load(exe.with_name("receipt.json"))
    pair.service.check_executable(exe)
    pair.backend.verified(pair.service.HERE / "vrx_meta_camera_service.cpp", pair.service.SOURCE_SHA256)
    catalog = pair.service.schedule.current_catalog()
    pair.service.schedule.check_embedded(exe, catalog)
    require(build.get("deployment_eligible") is False and not build.get("historical_binary_used_as_build_input")
            and linked.get("linked_backend_sha256") == pair.backend.digest(lib)
            and linked.get("mode") == "standalone_service" and linked.get("device_operations") == []
            and linked.get("readback_used_as_input") is False and linked.get("deployment_eligible") is False
            and linked.get("service") == data["members"]["bin/" + exe.name]
            and linked.get("source_sha256") == pair.service.SOURCE_SHA256
            and linked.get("catalog_sha256") == sha256(catalog).hexdigest()
            and linked.get("source_lock_sha256") == build["source_lock_sha256"]
            and linked.get("service_link_exit") == 0,
            "Camera service and backend receipts disagree")
    lock = pair.backend.load(pair.HERE / "build2-ordinary-lock.json")
    for name, pin in lock["ordinary_sources"].items():
        require(Path(name).name == name, "Unexpected camera source")
        pair.backend.verified(pair.HERE / "sources" / name, pin)
    staging._owner_acl(root, protected)
    sources = (Path(pair.__file__), Path(pair.backend.__file__), Path(pair.service.__file__),
               Path(pair.service.schedule.__file__), Path(pair.calibration.__file__), Path(pair.pose.__file__),
               pair.HERE / "build2-ordinary-lock.json", pair.HERE.parent / "controller-local-toolchain-lock.json")
    current = {p.relative_to(ROOT).as_posix(): build_system_ext_native.sha_file(p) for p in sources}
    require(data["sources"] == current, "Camera recipe or source lock changed")
    return paths


def art_members(run: Path) -> dict[str, Path]:
    """Require the full OAT trio from one independent V149 compiler run."""
    sys.path.insert(0, str(ROOT / "recipes/images/system_b"))
    import build_system_b

    files = build_system_b.checked_art([run], "system_ext_b")
    return {"framework/oat/arm64/" + name: path for name, path in files.items()}


def gateway(tag: str) -> dict[str, Path]:
    """Accept only a fresh recipe output tied to the locked pairing UI and tool sources."""
    import build_pose_gateway as pose

    validate_tag(tag)
    folder = OUT / "source_build" / tag / "pose-gateway"
    apk = folder / "pose-gateway.apk"
    receipt = folder / "receipt.json"
    for path in (apk, receipt):
        require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1,
                "Unexpected PoseGateway output link")
    report = json.loads(receipt.read_text("utf-8"))
    recipe = json.loads((pose.HERE / "sources.lock.json").read_text("utf-8"))
    require(report["status"] == "pose_gateway_built" and report["artifact"] == apk.name
            and report["sha256"] == pose.digest(apk)
            and report["bytes"] == apk.stat().st_size > 0
            and report["package"] == "local.vrx.posegateway.v2"
            and report["version_code"] == recipe["version_code"]
            and report["version_name"] == recipe["version_name"]
            and report["sources"] == pose.source_hashes() and report["signature_verified"] is True
            and report["historical_binary_used_as_build_input"] is False
            and report["readback_used_as_build_input"] is False and report["device_access"] is False,
            "Invalid PoseGateway source receipt")
    with ZipFile(apk) as archive:
        pose.verify_ui(archive)
        require(report["members"] == {name: sha256(archive.read(name)).hexdigest() for name in pose.MEMBERS},
                "Pairing DEX mismatch")
    return {POSE: apk}


def compare(volume, members: dict[str, Path]) -> None:
    """Compare content directly, without trusting a target hash from the build."""
    for name, path in members.items():
        inode = volume.inode_at("/" + name)
        require(inode.i_mode.value >> 12 == 8 and inode.i_size == path.stat().st_size, f"Wrong file: {name}")
        require(path.read_bytes() == inode.open().read(), f"Readback differs: {name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs=2)
    parser.add_argument("--compare-readback", action="store_true", help="Historical audit only")
    earlier_group = parser.add_mutually_exclusive_group()
    earlier_group.add_argument("--earlier-run")
    earlier_group.add_argument("--earlier-runs", nargs=2, help="Two source builds of the earlier eight files")
    parser.add_argument("--art-runs", type=Path, nargs=2, help="Two out/system_art builds with Oculus services")
    parser.add_argument("--camera-runs", nargs=2, help="Two separate camera-from-persist build tags")
    parser.add_argument("--pose-runs", nargs=2, help="Two source builds of PoseGateway")
    args = parser.parse_args()
    first, second = args.runs
    for tag in args.runs:
        validate_tag(tag)
    require(first != second, "Specify two distinct run names")
    a, b = [check_run(OUT / "source_build" / tag, LANES) for tag in args.runs]
    if args.camera_runs:
        require(args.camera_runs[0] != args.camera_runs[1], "Specify different camera runs")
        for inventory, tag in zip((a, b), args.camera_runs, strict=True):
            camera = private_camera(tag)
            require(not inventory.keys() & camera.keys(), "Camera pair overlaps another lane")
            inventory.update(camera)
    for tags, lookup in ((args.earlier_runs, earlier), (args.art_runs, art_members), (args.pose_runs, gateway)):
        if not tags:
            continue
        for inventory, tag in zip((a, b), tags, strict=True):
            group = lookup(tag)
            require(not inventory.keys() & group.keys(), "Overlapping source groups")
            inventory.update(group)
    require(a.keys() == b.keys(), "Different inventories")
    for name in a:
        require(not a[name].samefile(b[name]), f"Shared output: {name}")
        require(a[name].read_bytes() == b[name].read_bytes(), f"Run mismatch: {name}")
    extras = earlier(args.earlier_run) if args.earlier_run else {}
    require(not a.keys() & extras.keys(), "Overlapping member sets")
    anchor = None
    if args.compare_readback:
        with READBACK.open("rb") as stream:
            volume, anchor = reference(stream, "system_ext_b")
            compare(volume, a)
            compare(volume, b)
            compare(volume, extras)
    elif extras:
        raise ValueError("Use --earlier-runs for two independent builds")
    print(json.dumps({
        "partition": "system_ext_b", "reference": anchor, "runs": args.runs,
        "matches_both_runs": len(a), "readback_compared": args.compare_readback,
        "camera_runs": args.camera_runs, "pose_runs": args.pose_runs,
        "art_runs": [p.name for p in args.art_runs] if args.art_runs else None,
        "earlier_runs": args.earlier_runs,
        "earlier_run": args.earlier_run, "earlier_matches": len(extras),
        "distinct_paths": len(a) + len(extras),
        "complete_image_verified": False, "device_access": False,
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
