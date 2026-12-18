"""Run the available offline V365 recovery lanes; never produce a flash package."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

# Reuse the main driver's path/link guard and fresh output writer.
import build_v365_offline as driver

ROOT = Path(__file__).absolute().parents[1]


def recipes(tag: str) -> dict:
    """Return only the reviewed, fixed component commands for this invocation."""
    return {
        "layout-metadata": (
            "tests/super_layout_recovery/replay_stock_super_metadata.py",
            ["--stock-super", str(ROOT.parents[2] / "vrx_device_firmware_backup"
                                  / "GeekFlashTool_Readback_20261116195558772" / "super.img")],
            None, "stock_only_liblp_metadata_record_not_a_flash_image",
        ),
        "imu-packet": (
            "src/system_recovery/imu_packet/build.py", ["--run-name", f"imu-packet-{tag}"],
            f"out/system_recovery/imu-packet-{tag}/result.json",
            "serializer_rebuilt_and_synthetic_contract_passed",
        ),
        "color-timing": (
            "src/system_recovery/color_timing/build_color_clock.py", ["--run-id", tag],
            f"out/system_recovery/color_timing/{tag}/receipt.json", "isolated_color_timing_leaf_compiled",
        ),
        "camera-catalog": (
            "src/system_recovery/camera_catalog/build_catalog.py", ["--run-id", tag],
            f"out/system_recovery/camera_catalog/{tag}/receipt.json",
            "stock_catalog_rebuilt_exact_historical_component",
        ),
        "system-overlay": (
            "recipes/images/system_overlay/build_system_overlay.py", ["build", "--run-name", tag],
            f"out/system_overlay/{tag}/manifest.json", "system_b_ordinary_overlay_built",
        ),
        "system-composer": (
            "recipes/images/system_composer/build_system_composer.py", ["build", "--run-name", tag],
            f"out/system_composer/{tag}/build.json", "system_b_stock_composer_config_built",
        ),
        "system-vndk": (
            "recipes/images/system_vndk/build_system_vndk.py", ["build", "--run-name", tag],
            f"out/system_vndk/{tag}/build.json", "system_b_stock_vndk_staged",
        ),
        "odm-clocks-manifest": (
            "recipes/images/odm_clocks_manifest/manifest.py",
            ["build", "--run-dir", str(ROOT / "out" / f"odm-clocks-{tag}")],
            None, "ordinary_xml_built",
        ),
        "stock": (
            "tools/stage_vrx_stock_partitions.py", ["--run-name", f"stock-{tag}"],
            f"out/stock-{tag}/result.json", "stock_partitions_staged",
        ),
        "existing": (
            "tools/build_v365_offline.py", ["--mode", "components", "--run-name", f"run-{tag}"],
            f"out/independent_build/run-{tag}/result.json", "components_built_not_release",
        ),
        "camera": (
            "src/system-ext/camera_core_recovery/build_core.py", ["--run-id", tag],
            f"out/camera_core_recovery/{tag}/result.json", "camera_core_objects_compiled_only",
        ),
        "camera-link": (
            "tests/camera_core_link/run.py", ["--run-id", tag],
            f"out/camera_core_link/{tag}/verification.json",
            {
                0: "core_strict_link_passed_not_full_backend",
                2: "leaf_strict_link_passed_full_core_blocked",
            },
        ),
        "camera-qvr-pure": (
            "src/system-ext/camera_qvr_pure/build_and_relink.py",
            ["--base-run", tag, "--run-id", tag],
            f"out/camera_qvr_pure/{tag}/verification.json",
            {2: "three_pure_helpers_linked_nine_qvr_control_symbols_still_missing"},
        ),
        "controller": (
            "src/controller-pose-core/build_pose_codec.py", ["--android-only", "--run-name", tag],
            f"out/controller-pose-core/{tag}/verification.json", "android_object_built_host_not_run",
        ),
        "vendor-stock": (
            "recipes/images/vendor_stock/build_vendor_stock.py", ["--run-name", tag],
            f"out/vendor-stock/{tag}/receipt.json", "verified_stock_baseline_not_current_vendor",
        ),
        "system-ext-ui": (
            "src/system_recovery/build_stock_ui_subset.py",
            ["build", "--run-name", f"system-ext-stock-ui-{tag}"],
            f"out/system_recovery/system-ext-stock-ui-{tag}/build.json",
            "stock_system_ext_ui_subset_built",
        ),
        "controller-gateway": (
            "src/controller-gateway-core/build_gateway_core.py", ["--run-name", tag],
            f"out/controller-gateway-core/{tag}/verification.json",
            "android_link_and_elf_audit_passed",
        ),
        "space": (
            "src/system_recovery/build_space_bridge_local.py", ["--run-name", f"space-bridge-{tag}"],
            f"out/system_recovery/space-bridge-{tag}/verification.json", "compiled_candidate_not_deployed",
        ),
    }


def run_lane(output: Path, name: str, step: tuple) -> dict:
    """Run one audited command and classify failure separately from completion."""
    script, args, receipt, expected = step
    record = {"lane": name, "status": "failed"}
    try:
        # An existing receipt must never be mistaken for this fresh run.
        logs = output / f"{name}.log"
        receipt = receipt if receipt is not None else logs.relative_to(ROOT).as_posix()
        receipt_file = ROOT / receipt
        driver.no_links(receipt_file)
        if receipt_file.exists():
            raise ValueError("Found a previous receipt for this run name")
        script_file = driver.file_at(ROOT, script)
        with logs.open("xb") as stream:
            process = subprocess.run(
                [sys.executable, "-B", "-s", str(script_file), *args],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=1500,
            )
        record["exit_code"] = process.returncode
        accepted = expected if isinstance(expected, dict) else {0: expected}
        exit_status = accepted.get(process.returncode)
        if exit_status is None:
            raise ValueError(f"Component exited {process.returncode}: {logs.name}")
        receipt_file = driver.file_at(ROOT, receipt)
        if receipt_file.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("Component receipt unexpectedly large")
        result = json.loads(receipt_file.read_text(encoding="utf-8"))
        if name == "layout-metadata":
            if (result.get("kind") != exit_status or result.get("reference_input_read") is not False
                    or result.get("partition_payload_read") is not False
                    or result.get("whole_super_image_generated") is not False
                    or result.get("release_ready") is not False):
                raise ValueError("Layout builder did not return metadata-only output")
        elif result.get("status") != exit_status:
            raise ValueError("Component did not return the expected partial-build status")
        record.update(status=exit_status, receipt=receipt, receipt_sha256=driver.digest(receipt_file))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        record["error"] = str(error)
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", default="recovery-" + uuid.uuid4().hex[:10])
    parser.add_argument("--mode", choices=("full", "components"), default="full")
    parser.add_argument("--lanes", nargs="+", choices=tuple(recipes("example")))
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", args.run_name):
        parser.error("Run name must contain only lowercase letters, digits and hyphens")
    selection = recipes(args.run_name)
    if args.lanes:
        if len(args.lanes) != len(set(args.lanes)):
            parser.error("Duplicate lanes are not allowed")
        if args.mode == "full" and set(args.lanes) != set(selection):
            parser.error("Use components mode for a subset")
        selection = {key: selection[key] for key in args.lanes}
    followup = selection.pop("camera-qvr-pure", None)
    if followup:
        selection.setdefault("camera-link", recipes(args.run_name)["camera-link"])
    output = ROOT / "out/recovery_runs" / args.run_name
    try:
        driver.no_links(output)
        output.mkdir(parents=True, exist_ok=False)
        with ThreadPoolExecutor(max_workers=3) as executor:
            jobs = [executor.submit(run_lane, output, key, step) for key, step in selection.items()]
            records = [job.result() for job in jobs]
        if followup:
            if any(row.get("lane") == "camera-link" and
                   row.get("status") == "leaf_strict_link_passed_full_core_blocked" for row in records):
                records.append(run_lane(output, "camera-qvr-pure", followup))
            else:
                records.append({"lane": "camera-qvr-pure", "status": "failed",
                                "error": "Fresh base linker receipt did not show the expected partial result"})
        failed = any(record["status"] == "failed" for record in records)
        mode = args.mode
        exit_code = 1 if failed else (2 if mode == "full" else 0)
        status = (
            "component_build_failed" if failed else
            "components_built_full_rom_blocked" if mode == "full" else
            "recovery_components_built_not_release"
        )
        result = {
            "status": status,
            "mode": mode,
            "exit_code": exit_code,
            "complete_rom": False,
            "package_created": False,
            "readback_as_build_input": False,
            "device_operations": False,
            "lanes": records,
        }
        driver.write_json(output / "result.json", result)
        print(json.dumps(result))
        return exit_code
    except (OSError, ValueError) as error:
        print(json.dumps({"status": "runner_rejected", "error": str(error)}))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
