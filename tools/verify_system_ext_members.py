"""Verify two fresh SYSTEM_EXT member builds against the authenticated manual B base."""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src/system-ext"
OUT = ROOT / "out"
sys.path[:0] = [str(ROOT / "tools")] + [
    str(SRC / p) for p in ("config", "native_services", "tracking", "xrcb_overlay", "camera_backend_build2",
                          "pose_gateway_v32")
]
import build_config
import build_native
import build_tracking
import build_xrcb_overlay
from audit_system_trees import READBACK, reference, require
from build_sources import approved_pose, validate_tag

LANES = {
    "system-ext-native": build_native.OUTPUTS,
    "system-ext-tracking": build_tracking.TARGETS,
    "system-ext-config": build_config.PINS,
    "system-ext-xrcb": build_xrcb_overlay.PINS,
}
POSE = "app/VrxPoseGatewayV7/PoseGateway.apk"
POSE_PIN = "7355d76c25c7eb1a8ab3d4d0c755ad5c9e6d89dfded32b4e2451fab5cdb2f717"


def check_run(root: Path, registry: dict) -> dict[str, Path]:
    """Check the entire declared member set, not just paths offered by a receipt."""
    results = {}
    for lane, pins in registry.items():
        folder = root / lane
        receipt = json.loads((folder / "receipt.json").read_text("utf-8"))
        require(receipt["members"].keys() == pins.keys(), f"Unexpected inventory: {lane}")
        for name, pin in pins.items():
            require(name not in results, f"Duplicate member: {name}")
            path = folder / name
            require(path.resolve(strict=True) == path and path.is_file(), f"Unexpected link: {name}")
            data = path.read_bytes()
            identity = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
            require(identity == receipt["members"][name] and identity["sha256"] == pin,
                    f"Receipt or source pin mismatch: {name}")
            results[name] = path
    return results


def earlier(tag: str) -> dict[str, Path]:
    """Locate the eight existing non-private independent source outputs for comparison."""
    validate_tag(tag)
    run = OUT / "source_build" / tag
    imu = OUT / "system_recovery/imu_v336"
    return {
        "etc/init/vrx-meta-camera-service.rc": run / "camera-init-rc/vrx-meta-camera-service.rc",
        "etc/vrx-meta-camera.profile": run / "camera-profile/vrx-meta-camera.profile",
        "lib64/libmrengine.so": run / "mrengine/libmrengine.so",
        "etc/vintf/manifest.xml": run / "system-ext-vintf/manifest.xml",
        "bin/vrx-controller-scaffold": OUT / f"system-ext/controller-{tag}/vrx-controller-scaffold",
        "lib64/libvrx_meta_imu.so": imu / f"lib-{tag}/libvrx_meta_imu.so",
        "bin/vrx-meta-imu-service": imu / f"service-{tag}/vrx-meta-imu-service",
        "etc/init/vrx-meta-imu-service.rc": OUT / f"system_recovery/imu_service_rc_v238/rc-{tag}/vrx-meta-imu-service.rc",
    }


def private_camera(tag: str) -> dict[str, Path]:
    """Validate the two same-run source receipts and owner-only files before comparison."""
    import build_factory_pair as pair
    import validate_system_ext_b_staging as staging

    from build_sources import camera_destination
    root = camera_destination(tag)
    if not root.exists():
        # Standalone camera recipe callers may still supply the original protected sibling.
        root = pair.run_root(tag)
    manifest = json.loads((ROOT / staging.MANIFEST).read_text("utf-8"))
    request = (str(root), "backend-full-" + tag, "service-" + tag)
    found, state, issues = staging._local_camera_bindings(ROOT, manifest, request)
    require(not issues and state["private_output_opened"] and found == dict.fromkeys(pair.TARGETS, True),
            f"Camera receipt validation failed: {list(issues)}")
    receipt = staging._private_normal_path(root / "receipt.json", False)
    staging._owner_acl(root, [receipt])
    data = json.loads(receipt.read_text("utf-8"))
    require(data["run"] == tag and data["historical_receipt_sha256"] == pair.BUILD2_RECEIPT
            and data["inputs"] == {n: pin for n, pin in pair.SOURCES.values()}
            and data["readback_used_as_input"] is False and data["historical_binary_used_as_build_input"] is False
            and data["device_operations"] == [], "Invalid camera input record")
    require(data["members"] == {p: {"bytes": size, "sha256": pin} for p, (size, pin) in pair.TARGETS.items()},
            "Unexpected private members")
    sources = (Path(pair.__file__), Path(pair.backend.__file__), Path(pair.service.__file__),
               Path(pair.calibration.__file__), Path(pair.pose.__file__),
               pair.HERE / "build2-ordinary-lock.json", pair.HERE.parent / "controller-local-toolchain-lock.json")
    require(data["sources"] == {p.relative_to(ROOT).as_posix(): build_native.sha_file(p) for p in sources},
            "Camera recipe or source lock changed")
    return pair.locations(root, tag)


def art_members(run: Path) -> dict[str, Path]:
    """Require the full OAT trio from one independent V149 compiler run."""
    sys.path.insert(0, str(ROOT / "recipes/images/system_b"))
    import build_system_b

    files = build_system_b.checked_art([run], "system_ext_b")
    return {"framework/oat/arm64/" + name: path for name, path in files.items()}


def gateway(tag: str) -> dict[str, Path]:
    """Accept only a fresh recipe output tied to the locked Java, C++ and tool sources."""
    import build_gateway as pose

    validate_tag(tag)
    folder = OUT / "source_build" / tag / "pose-gateway-v32"
    apk = folder / "pose-gateway.apk"
    receipt = folder / "receipt.json"
    for path in (apk, receipt):
        require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1,
                "Unexpected PoseGateway output link")
    report = json.loads(receipt.read_text("utf-8"))
    require(report["status"] == "exact_pose_gateway_v32_rebuilt" and report["artifact"] == apk.name
            and report["sha256"] == POSE_PIN == pose.TARGET == pose.digest(apk)
            and report["bytes"] == apk.stat().st_size == 1213002
            and report["package"] == "local.vrx.posegateway.v2" and report["version_code"] == 32
            and report["sources"] == pose.source_hashes() and report["signature_verified"] is True
            and report["historical_binary_used_as_build_input"] is False
            and report["readback_used_as_build_input"] is False and report["device_access"] is False,
            "Invalid PoseGateway V32 source receipt")
    with ZipFile(apk) as archive:
        require(report["members"] == {name: sha256(archive.read(name)).hexdigest() for name in pose.MEMBERS},
                "PoseGateway DEX or native member mismatch")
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
    earlier_group = parser.add_mutually_exclusive_group()
    earlier_group.add_argument("--earlier-run")
    earlier_group.add_argument("--earlier-runs", nargs=2, help="Two source builds of the earlier eight files")
    parser.add_argument("--art-runs", type=Path, nargs=2, help="Two out/system_art builds with Oculus services")
    parser.add_argument("--camera-runs", nargs=2, help="Two separate camera-from-persist build tags")
    pose_group = parser.add_mutually_exclusive_group()
    pose_group.add_argument("--pose-apk", type=Path, help="Historical prebuilt comparison only")
    pose_group.add_argument("--pose-runs", nargs=2, help="Two source builds of PoseGateway V32")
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
    if args.pose_apk:
        extras[POSE] = approved_pose(args.pose_apk)
        require(build_native.sha_file(extras[POSE]) == POSE_PIN, "Unexpected PoseGateway APK")
    require(not a.keys() & extras.keys(), "Overlapping member sets")
    with READBACK.open("rb") as stream:
        volume, anchor = reference(stream, "system_ext_b")
        compare(volume, a)
        compare(volume, b)
        compare(volume, extras)
    print(json.dumps({
        "partition": "system_ext_b", "reference": anchor, "runs": args.runs,
        "matches_both_runs_and_readback": len(a),
        "camera_runs": args.camera_runs, "pose_runs": args.pose_runs,
        "art_runs": [p.name for p in args.art_runs] if args.art_runs else None,
        "earlier_runs": args.earlier_runs,
        "earlier_run": args.earlier_run, "earlier_matches": len(extras) - int(POSE in extras),
        "approved_prebuilt_checked": POSE in extras, "distinct_paths": len(a) + len(extras),
        "complete_image_verified": False, "device_access": False,
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
