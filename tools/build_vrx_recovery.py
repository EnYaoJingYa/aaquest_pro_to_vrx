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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_offline_components as driver

ROOT = Path(__file__).resolve().parents[1]

SYSTEM_EXT4_PREFLIGHT = "recipes/images/system_ext4_preflight/check_system_ext4_capacity.py"
PREFLIGHT_BLOCK = "capability_verification_required"
MAX_PREFLIGHT_RECEIPT = 128 * 1024
VENDOR_VOLUME_LANE = "vendor-volume-tables"
VENDOR_VOLUME_STATUS = "stock_only_vendor_audio_xml_built"
VENDOR_VOLUME_BYTES = 5_133
VENDOR_VOLUME_SHA = "74351f4549f191db2c51e3e05e74240d28817068147cfc3f0ef69bd933a6f951"
VENDOR_MULTIMEDIA_LANE = "vendor-multimedia"
VENDOR_MULTIMEDIA_STATUS = "stock_only_vendor_multimedia_built"
VENDOR_MULTIMEDIA_ARCHIVE = "vendor_multimedia_original_only.tar"
VENDOR_MULTIMEDIA_SHA = "0f572ad8d5e67e01cc1b990ab534f825636b6718a3e65ca6533334d9917ded94"
VENDOR_MULTIMEDIA_ORIGINAL_SHA = "684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b"
VENDOR_MULTIMEDIA_MAX_BYTES = 9 * 5_000_000 + 16 * 1024


def system_ext4_preflight(output: Path) -> dict:
    '''Run the fixed read-only preflight in full mode; it never authorizes assembly.'''
    record = {"status": "system_ext4_preflight_failed", "assembly_allowed": False, "deployable": False}
    log = output / "system-ext4-preflight.log"
    try:
        driver.no_links(log)
        relative = log.relative_to(ROOT).as_posix()
        script = driver.file_at(ROOT, SYSTEM_EXT4_PREFLIGHT)
        with log.open("xb") as stream:
            process = subprocess.run(
                [sys.executable, "-B", "-s", str(script)],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=300,
            )
        record["exit_code"] = process.returncode
        receipt = driver.file_at(ROOT, relative)
        if receipt.stat().st_size > MAX_PREFLIGHT_RECEIPT:
            raise ValueError("SYSTEM ext4 preflight receipt unexpectedly large")
        record.update(receipt=relative, receipt_sha256=driver.digest(receipt))
        result = json.loads(receipt.read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError("SYSTEM ext4 preflight did not return an object")
        donor = result.get("donor")
        tools = result.get("potential_tools")
        for key, item, field in (
            ("donor_status", donor, "status"), ("source_layout_status", donor, "source_layout_status"),
            ("android_builder_identity", tools, "android_builder_identity"),
        ):
            if isinstance(item, dict) and isinstance(item.get(field), str):
                record[key] = item[field]
        if process.returncode != 1:
            raise ValueError(f"Unexpected SYSTEM ext4 preflight exit {process.returncode}; expected intentional hold 1")
        flags = ("assembly_allowed", "deployable", "image_written", "tool_executed", "target_or_xattr_payloads_read")
        if (type(result.get("schema")) is not int or result["schema"] != 1 or
                result.get("status") != PREFLIGHT_BLOCK or result.get("metadata_preservation") != PREFLIGHT_BLOCK or
                any(result.get(key) is not False for key in flags)):
            raise ValueError("Invalid or unsafe SYSTEM ext4 preflight hold receipt")
        if (record.get("donor_status") not in ("pinned_original_verified", "original_not_present") or
                record.get("android_builder_identity") not in ("not_installed", "installed_unpinned")):
            raise ValueError("SYSTEM ext4 preflight receipt lacks the expected original or tool state")
        if record["donor_status"] == "pinned_original_verified":
            shared = donor.get("shared_blocks")
            expected_layout = "shared_blocks_present_read_only_source" if shared else "shared_blocks_not_declared"
            if (type(shared) is not bool or donor.get("direct_mutation_approved") is not False or
                    record.get("source_layout_status") != expected_layout or
                    not isinstance(donor.get("ro_compat"), str) or
                    not re.fullmatch(r"0x[0-9a-f]{8}", donor["ro_compat"]) or
                    bool(int(donor["ro_compat"], 16) & 0x4000) != shared):
                raise ValueError("Inconsistent SYSTEM ext4 original layout receipt")
        elif "source_layout_status" in record:
            raise ValueError("SYSTEM ext4 receipt claims layout for a missing original")
        blockers = [PREFLIGHT_BLOCK]
        if record["donor_status"] == "original_not_present":
            blockers.append("original_not_present")
        elif record.get("source_layout_status") == "shared_blocks_present_read_only_source":
            blockers.append("shared_blocks_present_read_only_source")
        if record["android_builder_identity"] == "not_installed":
            blockers.append("e2fsdroid_not_installed")
        else:
            blockers.append("e2fsdroid_installed_unpinned")
        record.update(status=PREFLIGHT_BLOCK, blockers=blockers)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        record["error"] = str(error)
    return record


def recipes(tag: str) -> dict:
    """Return only the reviewed, fixed component commands for this invocation."""
    return {
        "layout-metadata": (
            "tests/super_layout_recovery/replay_stock_super_metadata.py",
            [],
            None, "stock_only_liblp_metadata_record_not_a_flash_image",
        ),
        "imu-packet": (
            "src/system_recovery/imu_packet/build_imu_packet.py", ["--run-name", f"imu-packet-{tag}"],
            f"out/system_recovery/imu-packet-{tag}/result.json",
            "serializer_rebuilt_and_synthetic_contract_passed",
        ),
        "color-timing": (
            "src/system_recovery/color_timing/build_camera_color_clock.py", ["--run-id", tag],
            f"out/system_recovery/color_timing/{tag}/receipt.json", "isolated_color_timing_leaf_compiled",
        ),
        "camera-catalog": (
            "src/system_recovery/camera_catalog/generate_camera_catalog.py", ["--run-id", tag],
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
            "recipes/images/odm_clocks_manifest/generate_odm_clocks_manifest.py",
            ["build", "--run-dir", str(ROOT / "out" / f"odm-clocks-{tag}")],
            None, "ordinary_xml_built",
        ),
        "stock": (
            "tools/stage_vrx_stock_partitions.py", ["--run-name", f"stock-{tag}"],
            f"out/stock-{tag}/result.json", "stock_partitions_staged",
        ),
        "existing": (
            "tools/build_offline_components.py", ["--mode", "components", "--run-name", f"run-{tag}"],
            f"out/independent_build/run-{tag}/result.json", "components_built_not_release",
        ),
        "camera": (
            "src/system_ext/camera_core_recovery/build_camera_core.py", ["--run-id", tag],
            f"out/camera_core_recovery/{tag}/result.json", "camera_core_objects_compiled_only",
        ),
        "camera-link": (
            "tests/camera_core_link/check_camera_link.py", ["--run-id", tag],
            f"out/camera_core_link/{tag}/verification.json",
            {
                0: "core_strict_link_passed_not_full_backend",
                2: "leaf_strict_link_passed_full_core_blocked",
            },
        ),
        "camera-qvr-pure": (
            "src/system_ext/camera_qvr_pure/relink_camera_qvr.py",
            ["--base-run", tag, "--run-id", tag],
            f"out/camera_qvr_pure/{tag}/verification.json",
            {2: "three_pure_helpers_linked_nine_qvr_control_symbols_still_missing"},
        ),
        "controller": (
            "src/controller_pose_core/build_controller_pose_codec.py", ["--android-only", "--run-name", tag],
            f"out/controller_pose_core/{tag}/verification.json", "android_object_built_host_not_run",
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
            "src/controller_gateway_core/build_controller_gateway_core.py", ["--run-name", tag],
            f"out/controller_gateway_core/{tag}/verification.json",
            "android_link_and_elf_audit_passed",
        ),
        "space": (
            "src/system_recovery/build_local_space_bridge.py", ["--run-name", f"space-bridge-{tag}"],
            f"out/system_recovery/space-bridge-{tag}/verification.json", "compiled_candidate_not_deployed",
        ),
    }


def optional_recipes(tag: str) -> dict:
    """List component lanes available only by explicit selection."""
    return {
        VENDOR_VOLUME_LANE: (
            "recipes/images/vendor_volume_tables/extract_vendor_volume_tables.py",
            ["build", "--run-dir", str(ROOT / "out" / f"vendor-volume-tables-{tag}")],
            None, VENDOR_VOLUME_STATUS,
        ),
        VENDOR_MULTIMEDIA_LANE: (
            "recipes/images/vendor_multimedia/build_vendor_multimedia.py", ["--run-name", tag],
            f"out/vendor-multimedia-{tag}/result.json", VENDOR_MULTIMEDIA_STATUS,
        ),
    }


def vendor_volume_receipt(output: Path, result: dict) -> dict:
    """Bind the nonrelease receipt to the exact fresh XML and its digest."""
    flags = ("flashable", "full_vendor_matches", "manual_readback_used", "device_touched")
    if (result.get("status") != VENDOR_VOLUME_STATUS or
            any(result.get(flag) is not False for flag in flags)):
        raise ValueError("Volume-table receipt does not report an original-only XML build")
    relative = f"out/vendor-volume-tables-{output.name}/default_volume_tables.xml"
    artifact = driver.file_at(ROOT, relative)
    if (result.get("artifact") != str(artifact) or result.get("bytes") != VENDOR_VOLUME_BYTES or
            result.get("sha256") != VENDOR_VOLUME_SHA or artifact.stat().st_size != VENDOR_VOLUME_BYTES
            or driver.digest(artifact) != VENDOR_VOLUME_SHA):
        raise ValueError("Volume-table receipt or fresh XML identity differs from the reviewed resource")
    return {"artifact": relative, "artifact_sha256": VENDOR_VOLUME_SHA}


def vendor_multimedia_receipt(output: Path, result: dict) -> dict:
    """Bind the optional lane to the exact nine-file original TAR, never a readback."""
    flags = ("flashable", "full_vendor", "manual_readback_used", "device_touched", "release")
    if (result.get("status") != VENDOR_MULTIMEDIA_STATUS or type(result.get("file_count")) is not int
            or result["file_count"] != 9 or result.get("original_vendor_sha256") != VENDOR_MULTIMEDIA_ORIGINAL_SHA
            or any(result.get(flag) is not False for flag in flags)):
        raise ValueError("Multimedia receipt does not report the nine original-only assets")
    relative = f"out/vendor-multimedia-{output.name}/{VENDOR_MULTIMEDIA_ARCHIVE}"
    artifact = driver.file_at(ROOT, relative)
    if (result.get("archive") != str(artifact) or result.get("archive_sha256") != VENDOR_MULTIMEDIA_SHA
            or not 0 < artifact.stat().st_size <= VENDOR_MULTIMEDIA_MAX_BYTES
            or driver.digest(artifact) != VENDOR_MULTIMEDIA_SHA):
        raise ValueError("Multimedia receipt or fresh archive identity differs from the reviewed resource")
    return {"artifact": relative, "artifact_sha256": VENDOR_MULTIMEDIA_SHA}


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
        if not isinstance(result, dict):
            raise ValueError("Component receipt did not return an object")
        if name == "layout-metadata":
            if (result.get("kind") != exit_status
                    or result.get("stock_input") != "project_pinned_ordinary_liblp_v1"
                    or result.get("whole_stock_image_opened") is not False
                    or result.get("metadata_only_provenance") is not True
                    or result.get("independent_device_a_payload_proven") is not False
                    or result.get("reference_input_read") is not False
                    or result.get("partition_payload_read") is not False
                    or result.get("whole_super_image_generated") is not False
                    or result.get("release_ready") is not False):
                raise ValueError("Layout builder did not return metadata-only output")
        elif name == VENDOR_VOLUME_LANE:
            record.update(vendor_volume_receipt(output, result))
        elif name == VENDOR_MULTIMEDIA_LANE:
            record.update(vendor_multimedia_receipt(output, result))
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
    all_choices = recipes("example") | optional_recipes("example")
    parser.add_argument("--lanes", nargs="+", choices=tuple(all_choices))
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", args.run_name):
        parser.error("Run name must contain only lowercase letters, digits and hyphens")
    selection = recipes(args.run_name)
    if args.lanes:
        if len(args.lanes) != len(set(args.lanes)):
            parser.error("Duplicate lanes are not allowed")
        if args.mode == "full" and set(args.lanes) != set(selection):
            parser.error("Use components mode for a subset")
        available = selection | optional_recipes(args.run_name)
        selection = {key: available[key] for key in args.lanes}
    followup = selection.pop("camera-qvr-pure", None)
    if followup:
        selection.setdefault("camera-link", recipes(args.run_name)["camera-link"])
    output = ROOT / "out/recovery_runs" / args.run_name
    try:
        driver.no_links(output)
        output.mkdir(parents=True, exist_ok=False)
        preflight = system_ext4_preflight(output) if args.mode == "full" else None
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
        preflight_failed = preflight is not None and preflight["status"] != PREFLIGHT_BLOCK
        exit_code = 1 if failed or preflight_failed else (2 if mode == "full" else 0)
        status = (
            "component_build_failed" if failed else
            "system_ext4_preflight_failed" if preflight_failed else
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
        if preflight is not None:
            result["system_ext4_preflight"] = preflight
        driver.write_json(output / "result.json", result)
        print(json.dumps(result))
        return exit_code
    except (OSError, ValueError) as error:
        print(json.dumps({"status": "runner_rejected", "error": str(error)}))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
