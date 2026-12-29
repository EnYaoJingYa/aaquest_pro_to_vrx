"""Unified source-build entry point for the consolidated Quest Pro v74 / VRX project.

The driver invokes tracked source recipes. Ordinary products stay in out/,
private camera binaries are published into the ignored owner-only run directory.
It never opens readback images or contacts a device.
"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_retention
import validate_system_ext_b_staging as staging

ADB_MODES = ("open-dev", "secure")

def camera_destination(tag: str) -> Path:
    """Keep final private receipts with the portable project, never in Git."""
    validate_tag(tag)
    return ROOT / "out/camera" / ("aaquest_camera_" + tag)


def publish_camera(tag: str) -> None:
    """Move a verified same-volume camera result without rewriting its original receipts."""
    dest = camera_destination(tag)
    source = dest.with_name("stage-" + dest.name)
    staging._private_normal_path(dest.parent, True)
    staging._private_normal_path(source, True)
    receipt = staging._private_normal_path(source / "receipt.json", False)
    staging._owner_acl(source, [receipt])
    if os.path.lexists(dest) or json.loads(receipt.read_bytes()).get("run") != tag:
        raise ValueError("Conflicting camera destination or run")
    source.rename(dest)
    staging._owner_acl(dest, [dest / "receipt.json"])


@dataclass(frozen=True)
class Lane:
    lane_id: str
    group: str
    description: str
    script: str
    depends_on: tuple[str, ...] = ()


def lanes() -> dict[str, Lane]:
    rows = (
        Lane("camera-profile", "core", "生成相机 profile", "src/system_ext/camera_profile/generate_camera_profile.py"),
        Lane("camera-init-rc", "core", "生成相机服务启动声明", "src/system_ext/camera_init_rc/generate_camera_init_rc.py"),
        Lane("system-ext-vintf", "core", "生成框架 VINTF 清单", "src/system_ext/system_ext_vintf/generate_system_ext_vintf.py"),
        Lane("odm-clocks-manifest", "core", "生成 ODM 时钟接口声明", "recipes/images/odm_clocks_manifest/generate_odm_clocks_manifest.py"),
        Lane("odm-clocks", "core", "编译时钟查询 HAL", "src/odm/clocks/build_clocks.py"),
        Lane("odm-controller-session", "core", "编译手柄会话诊断程序", "src/odm/controller_session/build_controller_session.py"),
        Lane("odm-head-helper", "core", "编译手柄与头部追踪辅助程序", "src/odm/build_controller_head_helper.py"),
        Lane("odm-xr-apex", "sdk", "从原厂分区重建 XR APEX", "recipes/images/odm_apex/build_xr_apex.py"),
        Lane("odm-b", "sdk", "构建 ODM B 槽镜像", "recipes/images/odm_b/build_odm_b.py"),
        Lane("controller-registered", "core", "将 Nordic 手柄数据交给 Quest 原生追踪", "src/system_ext/build_controller_scaffold.py"),
        Lane("imu-rc", "core", "生成 IMU 服务启动声明", "src/system_recovery/imu_service_rc/generate_imu_service_rc.py"),
        Lane("camera-catalog", "core", "生成相机世界追踪目录", "src/system_recovery/camera_catalog/generate_camera_catalog.py"),
        Lane("camera-core", "core", "编译相机核心对象", "src/system_ext/camera_core_recovery/build_camera_core.py"),
        Lane("display-check", "core", "编译显示诊断工具", "src/system_vendor_rebuild/build_display_check.py"),
        Lane("space-bridge-local", "core", "链接空间坐标桥", "src/system_recovery/build_local_space_bridge.py"),
        Lane("product-b", "core", "构建 PRODUCT B 槽镜像", "recipes/images/product_b/build_product_b.py"),
        Lane("vendor-b", "core", "构建 VENDOR B 槽镜像", "recipes/images/vendor_b/build_vendor_b.py"),
        Lane("system-base", "core", "准备 SYSTEM 原厂底板", "recipes/images/system_base/build_system_base.py"),
        Lane("system-services-jar", "sdk", "生成修改后的 services.jar", "recipes/images/system_services_jar/build_services_jar.py"),
        Lane("system-art", "sdk", "用原厂 ARM64 编译器生成 ART 文件",
             "recipes/images/system_art/build_system_art.py", ("system-services-jar",)),
        Lane("system-b", "sdk", "构建 SYSTEM B 槽镜像",
             "recipes/images/system_b/build_system_b.py", ("system-base", "system-services-jar", "system-art")),
        Lane("system-vndk", "core", "核对并准备 VNDK APEX", "recipes/images/system_vndk/build_system_vndk.py"),
        Lane("system-composer", "core", "生成 Composer 兼容矩阵", "recipes/images/system_composer/build_system_composer.py"),
        Lane("system-overlay", "core", "生成 SYSTEM 两文件对照包", "recipes/images/system_overlay/build_system_overlay.py"),
        Lane("vendor-multimedia", "core", "核对原厂影音资源", "recipes/images/vendor_multimedia/build_vendor_multimedia.py"),
        Lane("vendor-volume-tables", "core", "核对原厂音量表", "recipes/images/vendor_volume_tables/extract_vendor_volume_tables.py"),
        Lane("camera-backend-independent", "core", "编译相机后端独立对象", "src/system_ext/camera_backend/build_camera_backend.py"),
        Lane("mrengine", "sdk", "从原厂库和汇编补丁重建 MR 引擎", "src/system_ext/mrengine/build_mrengine.py"),
        Lane("system-ext-native", "sdk", "编译硬件服务和工厂派生成员", "src/system_ext/native_services/build_system_ext_native.py"),
        Lane("system-ext-tracking", "sdk", "编译追踪与启动光学适配", "src/system_ext/tracking/build_system_ext_tracking.py"),
        Lane("system-ext-config", "core", "生成硬件和服务配置", "src/system_ext/config/build_system_ext_config.py"),
        Lane("system-ext-xrcb", "sdk", "生成并签名 XRCB 资源覆盖包", "src/system_ext/xrcb_overlay/build_xrcb_overlay.py"),
        Lane("imu-library", "sdk", "编译 IMU 库", "src/system_recovery/imu_library/build_imu_library.py"),
        Lane("imu-service", "sdk", "编译 IMU 服务", "src/system_recovery/imu_service/build_imu_service.py"),
        Lane("camera-backend", "private", "用授权私有头文件编译相机后端", "src/system_ext/camera_backend/build_camera_backend.py"),
        Lane("camera-service", "private", "用授权私有头文件编译相机服务", "src/system_ext/camera_service/build_camera_service.py", ("camera-backend",)),
        Lane("camera-from-persist", "private", "用原厂 persist 编译相机后端及服务", "src/system_ext/camera_backend/build_camera_factory_pair.py"),
        Lane("pose-gateway", "sdk", "编译并签名 VRX 手柄配对界面",
             "src/system_ext/pose_gateway/build_pose_gateway.py"),
        Lane("system-ext-b", "assembly", "构建 SYSTEM_EXT B 槽镜像",
             "recipes/images/system_ext_b/build_system_ext_b.py",
             ("camera-profile", "camera-init-rc", "system-ext-vintf", "controller-registered", "imu-rc",
              "mrengine", "system-ext-native", "system-ext-tracking", "system-ext-xrcb", "system-ext-config",
              "imu-library", "imu-service", "system-art", "camera-from-persist", "pose-gateway")),
        *(Lane(name, "assembly", desc, "tools/build_firmware.py",
               ("product-b", "vendor-b", "odm-b", "system-b", "system-ext-b"))
          for name, desc in (("firmware", "仅导出相对 VRX 1154 原厂有变化的镜像"),
                             ("firmware-stock", "导出全部系统镜像及原厂配套分区"),
                             ("super-a", "生成仅 A 有数据的 super.img"),
                             ("super-b", "生成仅 B 有数据的 super.img"))),
    )
    return {row.lane_id: row for row in rows}


def require_path(relative: str, kind: str = "file") -> Path:
    path = ROOT / relative
    valid = path.is_file() if kind == "file" else path.is_dir()
    if not valid:
        raise FileNotFoundError(f"Missing required {kind}: {relative}")
    return path


def command_for(lane_id: str, tag: str, run_root: Path, sdk_root: Path | None,
                private_root: Path | None, adb_mode: str = "open-dev") -> tuple[list[str], int]:
    script = lanes()[lane_id].script
    base = [sys.executable, "-B", script]
    if lane_id in ("firmware", "firmware-stock", "super-a", "super-b"):
        return [*base, "--run-name", tag, "--target", lane_id], 3600
    if lane_id == "camera-profile":
        return [*base, "--output-dir", str(run_root / "camera-profile")], 120
    if lane_id == "camera-init-rc":
        return [*base, "--output-dir", str(run_root / "camera-init-rc")], 120
    if lane_id == "system-ext-vintf":
        return [*base, "--output-dir", str(run_root / "system-ext-vintf")], 120
    if lane_id == "odm-clocks-manifest":
        return [*base, "build", "--run-dir", str(run_root / "odm-clocks-manifest")], 300
    if lane_id == "odm-clocks":
        return [*base, "--run-name", f"clocks-local-{tag}"], 600
    if lane_id == "odm-controller-session":
        return [*base, "--run-name", f"controller-session-local-{tag}"], 600
    if lane_id == "odm-head-helper":
        return [
            *base,
            "--llvm-bin", "toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64/bin",
            "--headers", "inputs/dependencies/toolchains/aosp_vndk31_headers_2df3781.tar.gz",
            "--vndk", "inputs/dependencies/android_12l_gsi/gsi_vndk_v30.apex",
            "--quest-system", "inputs/quest_pro_v74/partitions/quest_system.img",
            "--debugfs", "toolchain/local/ext4/debugfs.exe",
            "--run-name", f"head-{tag}",
        ], 600
    if lane_id == "odm-xr-apex":
        if sdk_root is None:
            raise ValueError("--sdk-root is required for the odm-xr-apex lane")
        return [
            *base,
            "--quest-odm", "inputs/quest_pro_v74/partitions/quest_odm.img",
            "--vrx-dtbo-a", "inputs/vrx_1154/partitions/dtbo_a.img",
            "--vrx-dtbo-b", "inputs/vrx_1154/partitions/dtbo_b.img",
            "--vrx-persist", "inputs/device/vrx_1154/vrx_persist.img",
            "--runtime-keys", "inputs/device/rom_runtime_dev_keys",
            "--toolchain", "toolchain/local/ext4",
            "--ext4-module", "toolchain/local/python-ext4",
            "--sdk-root", str(sdk_root),
            "--output", str(ROOT / "out/odm_apex" / f"source-{tag}"),
        ], 1800
    if lane_id == "odm-b":
        if sdk_root is None:
            raise ValueError("--sdk-root is required for the odm-b lane")
        return [
            *base,
            "--source", "inputs/vrx_1154/partitions/vrx_odm_b.img",
            "--quest-odm", "inputs/quest_pro_v74/partitions/quest_odm.img",
            "--vrx-dtbo-a", "inputs/vrx_1154/partitions/dtbo_a.img",
            "--vrx-dtbo-b", "inputs/vrx_1154/partitions/dtbo_b.img",
            "--quest-vendor", "inputs/quest_pro_v74/partitions/quest_vendor.img",
            "--quest-system", "inputs/quest_pro_v74/partitions/quest_system.img",
            "--vrx-persist", "inputs/device/vrx_1154/vrx_persist.img",
            "--vndk-apex", "inputs/dependencies/android_12l_gsi/gsi_vndk_v30.apex",
            "--headers", "inputs/dependencies/toolchains/aosp_vndk31_headers_2df3781.tar.gz",
            "--runtime-keys", "inputs/device/rom_runtime_dev_keys",
            "--toolchain", "toolchain/local/ext4",
            "--ext4-module", "toolchain/local/python-ext4",
            "--sdk-root", str(sdk_root),
            "--output", str(ROOT / "out/odm_b" / f"source-{tag}"),
        ], 2400
    if lane_id == "controller-registered":
        return [*base, "--local-deps", "--run-name", f"aligned-{tag}"], 900
    if lane_id == "imu-rc":
        return [*base, "--run-id", f"rc-{tag}"], 120
    if lane_id == "camera-catalog":
        return [*base, "--run-id", f"catalog-{tag}"], 300
    if lane_id == "camera-core":
        return [*base, "--run-id", f"core-{tag}"], 900
    if lane_id == "display-check":
        return [*base, "--run-name", f"display-check-{tag}"], 600
    if lane_id == "space-bridge-local":
        return [*base, "--run-name", f"space-bridge-{tag}"], 600
    if lane_id == "product-b":
        return [
            *base,
            "--source", "inputs/quest_pro_v74/partitions/quest_product.img",
            "--toolchain", "toolchain/local/ext4",
            "--ext4-module", "toolchain/local/python-ext4",
            "--output", str(ROOT / "out/product" / f"source-{tag}"),
        ], 1200
    if lane_id == "vendor-b":
        return [
            *base,
            "--source", "inputs/vrx_1154/partitions/vrx_vendor_b.img",
            "--donor", "inputs/quest_pro_v74/partitions/quest_vendor.img",
            "--toolchain", "toolchain/local/ext4",
            "--ext4-module", "toolchain/local/python-ext4",
            "--output", str(ROOT / "out/vendor_b" / f"source-{tag}"),
        ], 1800
    if lane_id == "system-base":
        return [
            *base,
            "--quest-system", "inputs/quest_pro_v74/partitions/quest_system.img",
            "--quest-vendor", "inputs/quest_pro_v74/partitions/quest_vendor.img",
            "--vrx-system-ext", "inputs/vrx_1154/partitions/vrx_system_ext_b.img",
            "--vndk-apex", "inputs/dependencies/android_12l_gsi/gsi_vndk_v30.apex",
            "--toolchain", "toolchain/local/ext4",
            "--ext4-module", "toolchain/local/python-ext4",
            "--output", str(ROOT / "out/system_base" / f"source-{tag}"),
        ], 1800
    if lane_id == "system-services-jar":
        if sdk_root is None:
            raise ValueError("--sdk-root is required for the system-services-jar lane")
        return [
            *base,
            "--quest-system", "inputs/quest_pro_v74/partitions/quest_system.img",
            "--build-tools", str(sdk_root / "build-tools" / "35.0.0"),
            "--ext4-module", "toolchain/local/python-ext4",
            "--output", str(ROOT / "out/system_services_jar" / f"source-{tag}"),
        ], 300
    if lane_id in ("system-art", "system-b"):
        jar = ROOT / "out/system_services_jar" / f"source-{tag}" / "services.jar"
        art = ROOT / "out/system_art" / f"source-{tag}"
        if lane_id == "system-art":
            return [sys.executable, "-I", "-B", "-u", script, "--jar", str(jar), "--output", str(art)], 23000
        system_base = ROOT / "out/system_base" / f"source-{tag}" / "system.base.img"
        return [
            *base, "--system-base", str(system_base), "--jar", str(jar), "--art-runs", str(art),
            "--output", str(ROOT / "out/system_b" / f"source-{tag}"), "--adb-mode", adb_mode,
        ], 1800
    if lane_id == "system-vndk":
        return [*base, "build", "--run-name", tag], 300
    if lane_id == "system-composer":
        return [*base, "build", "--run-name", tag], 300
    if lane_id == "system-overlay":
        return [*base, "build", "--run-name", tag], 600
    if lane_id == "vendor-multimedia":
        return [*base, "--run-name", tag], 600
    if lane_id == "vendor-volume-tables":
        return [*base, "build", "--run-dir", str(run_root / "vendor-volume-tables")], 300
    if lane_id == "camera-backend-independent":
        return [*base, "--compile-independent", "--run-id", f"independent-{tag}"], 900
    if lane_id == "system-ext-config":
        return [*base, "--output-dir", str(run_root / lane_id)], 300
    if lane_id in ("mrengine", "system-ext-native", "system-ext-tracking", "system-ext-xrcb", "pose-gateway"):
        if sdk_root is None:
            raise ValueError(f"--sdk-root is required for the {lane_id} lane")
        return [*base, "--sdk-root", str(sdk_root), "--output-dir", str(run_root / lane_id)], 1200
    if lane_id == "imu-library":
        if sdk_root is None:
            raise ValueError("--sdk-root is required for the imu-library lane")
        return [*base, "--sdk-root", str(sdk_root), "--run-id", f"lib-{tag}"], 1200
    if lane_id == "imu-service":
        if sdk_root is None:
            raise ValueError("--sdk-root is required for the imu-service lane")
        return [*base, "--sdk-root", str(sdk_root), "--run-id", f"service-{tag}"], 1200
    if lane_id == "camera-from-persist":
        return [*base, "--run-name", tag], 1800
    if lane_id == "system-ext-b":
        if private_root is not None:
            raise ValueError("SYSTEM_EXT_B requires the factory camera build")
        return [
            *base, "--run", tag, "--earlier", tag, "--camera", tag,
            "--art", str(ROOT / "out/system_art" / f"source-{tag}"), "--pose-run", tag,
            "--output", str(ROOT / "out/system_ext_b" / f"source-{tag}"),
        ], 3600
    if lane_id == "camera-backend":
        if private_root is None:
            raise ValueError("--private-camera-root is required for the camera-backend lane")
        private_root = private_root.resolve()
        pin = "generated_header.sha256"
        if not (private_root / pin).is_file():
            pin = "calibration-header.sha256"
        for name in ("vrx_qvr_camera_factory_calibration.h", pin):
            if not (private_root / name).is_file():
                raise FileNotFoundError(f"Missing private camera input: {name}")
        return [
            *base,
            "--run-id", f"src-{tag}",
            "--private-output-root", str(private_root),
            "--factory-header", str(private_root / "vrx_qvr_camera_factory_calibration.h"),
            "--factory-header-pin-file", str(private_root / pin),
        ], 1200
    if lane_id == "camera-service":
        if private_root is None:
            raise ValueError("--private-camera-root is required for the camera-service lane")
        private_root = private_root.resolve()
        for name in ("vrx_qvr_camera_factory_head.h", "generated_head_pose_header.sha256"):
            if not (private_root / name).is_file():
                raise FileNotFoundError(f"Missing private camera input: {name}")
        receipt = private_root / f"backend-src-{tag}" / "receipt.json"
        if not receipt.is_file():
            raise FileNotFoundError(
                f"Fresh backend receipt is required before service build: {receipt.name}"
            )
        return [
            *base,
            "--private-root", str(private_root),
            "--new-backend-receipt", str(receipt),
            "--run-id", f"svc-{tag}",
        ], 900
    raise ValueError(f"Unknown lane: {lane_id}")


def validate_tag(tag: str) -> None:
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,20}", tag) is None:
        raise ValueError("Run name must be 1-21 lowercase letters, digits or hyphens")


def selected_lanes(args, registry: dict[str, Lane]) -> list[str]:
    if args.all:
        selected = [
            name for name, lane in registry.items()
            if lane.group in ("core", "sdk")
        ]
        if args.include_private_camera:
            selected.extend(
                name for name, lane in registry.items() if lane.group == "private"
            )
            if not getattr(args, "private_camera_root", None):
                selected.append("system-ext-b")
    elif args.group:
        selected = [
            name for name, lane in registry.items() if lane.group == args.group
        ]
        if args.group == "private" and args.include_private_camera is False:
            selected = []
            raise ValueError("Private group requires --include-private-camera")
    else:
        selected = list(args.lanes or ())
    # The complete factory path replaces the two manual-header steps when
    # no legacy binding was supplied. Do not compile the pair twice.
    if args.all or args.group == "private":
        skip = ({"camera-from-persist"} if getattr(args, "private_camera_root", None)
                else {"camera-backend", "camera-service"})
        selected = [name for name in selected if name not in skip]
    if ("camera-from-persist" in selected or "system-ext-b" in selected) and (
            {"camera-backend", "camera-service"} & set(selected) or getattr(args, "private_camera_root", None)):
        raise ValueError("Choose either the factory build or a manual camera binding")
    if not selected:
        raise ValueError("Select --lanes, --group, or --all")
    # Add declared dependencies while preserving registry order.
    required = set(selected)
    if len(required.intersection({"firmware", "firmware-stock", "super-a", "super-b"})) > 1:
        raise ValueError("Select only one package target per run")
    changed = True
    while changed:
        changed = False
        for name in tuple(required):
            for dependency in registry[name].depends_on:
                if dependency not in required:
                    required.add(dependency)
                    changed = True
    return [name for name in registry if name in required]


def script_catalog(registry: dict[str, Lane]) -> list[dict[str, str]]:
    """Index project sources only. Never import or execute the scripts being listed."""
    entries: dict[str, list[str]] = {}
    for lane in registry.values():
        entries.setdefault(lane.script, []).append(f"{lane.lane_id}（{lane.description}）")
    # Optional descriptions from the operator's guide. Treat all cells as text.
    notes = {}
    guide = ROOT / "docs/SCRIPTS.md"
    if guide.is_file():
        for line in guide.read_text("utf-8").splitlines():
            match = re.fullmatch(r"\| \[.+?\]\(\.\./((?:tools|src|recipes|tests)/[\w./-]+)\) \| (.+?) \| (.+?) \|", line)
            if match:
                name, purpose, example = match.groups()
                notes[name] = f"{purpose}  {example}".replace("`", "")
    paths = [ROOT / "vrx.ps1"]
    for name in ("tools", "recipes", "src", "tests"):
        for folder, dirs, files in os.walk(ROOT / name):
            dirs[:] = [d for d in dirs if d not in {"__pycache__", ".git", "out", "local"}]
            paths.extend(Path(folder) / f for f in files if f.endswith((".py", ".ps1", ".sh")))
    rows = []
    for path in sorted(paths):
        key = path.relative_to(ROOT).as_posix()
        if key in entries:
            usage = "构建目标 " + " / ".join(entries[key])
        elif key == "vrx.ps1":
            usage = "工程入口，见 README.md"
        elif key in notes:
            usage = notes[key]
        elif path.name.startswith("test_") and path.suffix == ".py":
            usage = f"测试  -m unittest discover -s {path.parent.relative_to(ROOT).as_posix()} -p {path.name}"
        else:
            usage = "尚未登记用法，请查阅脚本源码"
        rows.append({"script": key, "usage": usage})
    return rows


def describe(rows: list[Lane]) -> None:
    """Report the exact build registry or its ordered dependency closure."""
    print(json.dumps([
        {"lane": row.lane_id, "group": row.group, "description": row.description,
         "script": row.script, "depends_on": list(row.depends_on)}
        for row in rows
    ], indent=2))


class RecipeFailed(Exception):
    """A source recipe failed after printing its diagnostics."""


def resolve_jobs(requested: int) -> int:
    """Resolve the maximum number of concurrent independent lanes."""
    if requested < 0 or requested > 64:
        raise ValueError("--jobs must be between 0 and 64")
    if requested:
        return requested
    return max(1, min(4, os.cpu_count() or 1))


def run_lane_graph(selected: list[str], dependencies: dict[str, set[str]], jobs: int,
                   worker, should_stop, on_start=None, on_done=None) -> dict[str, object]:
    """Run independent lanes concurrently while preserving declared dependencies."""
    if jobs < 1:
        raise ValueError("jobs must be positive")
    positions = {name: index for index, name in enumerate(selected)}
    pending = set(selected)
    completed: set[str] = set()
    running = {}
    outcomes: dict[str, object] = {}
    stopped = False

    def submit_ready(pool: ThreadPoolExecutor) -> None:
        for name in selected:
            if len(running) >= jobs:
                break
            if name not in pending or not dependencies[name] <= completed:
                continue
            pending.remove(name)
            if on_start is not None:
                on_start(name)
            running[pool.submit(worker, name)] = name

    with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="vrx-lane") as pool:
        submit_ready(pool)
        while running:
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            batch = []
            for future in finished:
                name = running.pop(future)
                batch.append((name, future.result()))
            for name, outcome in sorted(batch, key=lambda item: positions[item[0]]):
                outcomes[name] = outcome
                completed.add(name)
                if on_done is not None:
                    on_done(name, outcome)
                if should_stop(outcome):
                    stopped = True
            if not stopped:
                submit_ready(pool)
    if pending and not stopped:
        raise ValueError("Unsatisfied lane dependencies: " + ", ".join(sorted(pending)))
    return outcomes


def execute_build(args: argparse.Namespace, tag: str, selected: list[str], registry: dict[str, Lane]) -> str:
    if "camera-from-persist" in selected:
        dest = camera_destination(tag)
        if os.path.lexists(dest) or os.path.lexists(dest.with_name("stage-" + dest.name)):
            raise ValueError("Camera run already exists")
        dest.parent.mkdir(parents=True, exist_ok=True)
        staging._private_normal_path(dest.parent, True)
    sdk_root = args.sdk_root.resolve() if args.sdk_root else None
    private_root = (
        args.private_camera_root.resolve() if args.private_camera_root else None
    )
    run_root = ROOT / "out/source_build" / tag
    if run_root.exists():
        raise ValueError("Run tag already exists; choose a fresh --run-name")
    run_root.mkdir(parents=True)
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONUTF8"] = "1"
    jobs = resolve_jobs(int(getattr(args, "jobs", 0)))
    selected_set = set(selected)
    dependencies: dict[str, set[str]] = {}
    for name in selected:
        missing = set(registry[name].depends_on) - selected_set
        if missing:
            raise ValueError(f"Lane {name} is missing dependencies: {sorted(missing)}")
        dependencies[name] = set(registry[name].depends_on)
    positions = {name: index + 1 for index, name in enumerate(selected)}

    def run_lane(name: str) -> dict[str, object]:
        lane = registry[name]
        command, timeout = command_for(
            name, tag, run_root, sdk_root, private_root, adb_mode=args.adb_mode
        )
        if name == "system-art" and args.art_backend == "quest":
            command.append("--quest")
        script_sha256 = hashlib.sha256((ROOT / lane.script).read_bytes()).hexdigest()
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            # The ARM64 compiler can take over an hour. Forward its heartbeat.
            stdout=None if name == "system-art" else subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        row = {"lane": name, "script": lane.script, "script_sha256": script_sha256,
               "exit_code": completed.returncode}
        if completed.returncode != 0:
            return {"row": {**row, "error": "lane_failed"},
                    "stdout": completed.stdout, "stderr": completed.stderr}
        if hashlib.sha256((ROOT / lane.script).read_bytes()).hexdigest() != script_sha256:
            raise ValueError(f"Build script changed during execution: {lane.script}")
        if name == "camera-from-persist":
            publish_camera(tag)
        return {"row": row, "stdout": completed.stdout, "stderr": completed.stderr}

    def announce(name: str) -> None:
        print(f"[{positions[name]}/{len(selected)}] {name}: {registry[name].description}", flush=True)

    def report_done(name: str, outcome: dict[str, object]) -> None:
        row = outcome["row"]
        state = "done" if row["exit_code"] == 0 else "failed"
        print(f"[{positions[name]}/{len(selected)}] {name}: {state}", flush=True)

    outcomes = run_lane_graph(
        selected, dependencies, jobs, run_lane,
        should_stop=lambda outcome: outcome["row"]["exit_code"] != 0,
        on_start=announce, on_done=report_done,
    )
    results = [outcomes[name]["row"] for name in selected if name in outcomes]
    failed = [name for name in selected
              if name in outcomes and outcomes[name]["row"]["exit_code"] != 0]
    if failed:
        name = failed[0]
        outcome = outcomes[name]
        print(json.dumps({
            "status": "source_build_failed",
            "failed_lane": name,
            "exit_code": outcome["row"]["exit_code"],
            "stdout_tail": (outcome["stdout"] or "")[-4000:],
            "stderr_tail": (outcome["stderr"] or "")[-4000:],
            "results": results,
        }, ensure_ascii=False))
        raise RecipeFailed
    if args.image:
        subprocess.run([sys.executable, "-I", "-B", "tools/build_firmware.py",
                        "--image", args.image, "--run-name", tag], cwd=ROOT, env=environment, check=True)
    receipt = json.dumps({
        "image": args.image,
        "status": "source_build_passed",
        "run_name": tag,
        "lanes": results,
        "outputs_gitignored": True,
        "device_access": args.art_backend == "quest" and "system-art" in selected,
        "art_backend": args.art_backend if "system-art" in selected else None,
        "adb_mode": args.adb_mode,
        "readback_used_as_input": False,
        "full_package_created": False,
    }, ensure_ascii=False)
    with (run_root / "result.json").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(receipt + "\n")
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--list", action="store_true", help="List build targets and exit")
    view.add_argument("--scripts", action="store_true", help="List project scripts without executing them")
    view.add_argument("--plan", action="store_true", help="Show selected targets in build order without running them")
    parser.add_argument("--all", action="store_true",
                        help="Build all core and SDK lanes (plus private when included)")
    parser.add_argument("--group", choices=("core", "sdk", "private"))
    parser.add_argument("--lanes", nargs="+")
    parser.add_argument("--image", help="Build and export a single development image")
    parser.add_argument("--run-name", help="Fresh run tag; defaults to a random tag")
    parser.add_argument("--art-backend", choices=("windows", "quest"), default="windows")
    parser.add_argument("--adb-mode", choices=ADB_MODES, default="open-dev",
                        help="SYSTEM_B ADB policy (default: open-dev)")
    parser.add_argument("--jobs", type=int, default=0,
                        help="Maximum concurrent independent lanes (0: auto, default 4)")
    parser.add_argument("--sdk-root", type=Path,
                        help="Android SDK containing NDK 27.3.13750724 and Build Tools 35.0.0")
    parser.add_argument("--private-camera-root", type=Path,
                        help="Owner-only directory containing the authorized private camera headers and pins")
    parser.add_argument("--include-private-camera", action="store_true",
                        help="Include the camera pair from locked persist or supplied private binding")
    args = parser.parse_args(argv)

    registry = lanes()
    if args.scripts:
        print(json.dumps(script_catalog(registry), indent=2))
        return 0
    if args.list:
        describe(list(registry.values()))
        return 0
    try:
        tag = args.run_name or ("src-" + uuid.uuid4().hex[:8])
        validate_tag(tag)
        if args.lanes:
            unknown = [name for name in args.lanes if name not in registry]
            if unknown:
                raise ValueError("Unknown lanes: " + ", ".join(unknown))
            if len(args.lanes) != len(set(args.lanes)):
                raise ValueError("Duplicate lanes are not allowed")
        if args.image:
            if args.lanes or args.all or args.group:
                raise ValueError("Choose either a single export or build lanes")
            match = re.fullmatch(r"(system|system_ext|product|vendor|odm)(?:_[ab])?\.img", args.image)
            if match:
                args.lanes = [match[1].replace("_", "-") + "-b"]
        selected = [] if args.image and not args.lanes else selected_lanes(args, registry)
        if args.plan:
            describe([registry[name] for name in selected])
            return 0
        if "camera-backend" in selected and args.private_camera_root is None:
            raise ValueError("Use camera-from-persist or supply --private-camera-root for manual headers")
        local_sdk = ROOT / "toolchain/local/android-sdk"
        if not args.sdk_root and local_sdk.is_dir():
            args.sdk_root = local_sdk
        if any(registry[name].group == "sdk" for name in selected) and not args.sdk_root:
            raise ValueError("Selected build requires --sdk-root")
        with build_retention.publication(ROOT, tag, selected, args.image):
            receipt = execute_build(args, tag, selected, registry)
        print(receipt)
        return 0
    except RecipeFailed:
        return 1
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({
            "status": "source_build_rejected",
            "error": str(error),
        }, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
