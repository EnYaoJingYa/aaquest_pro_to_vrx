"""Verify current image outputs and optionally audit a historical pair against readback."""

from __future__ import annotations

import argparse
import io
import json
import re
import struct
import subprocess
import tempfile
import sys
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]
import audit_system_trees as audit
from recipes.images.odm_b import build_odm_b as odm
from recipes.images.product_b import build_product_b as product
from recipes.images.vendor_b import build_vendor_b as vendor
from verify_active_slot import _read_json
from verify_build_metadata import _regular_path
from verify_odm_b_readback import require

IMAGES = {
    "product_b": ("product", "product.candidate.img"),
    "vendor_b": ("vendor_b", "vendor.candidate.img"),
    "odm_b": ("odm_b", "odm.img"),
    "system_b": ("system_b", "system_b.img"),
    "system_ext_b": ("system_ext_b", "system_ext_b.img"),
}
TOOLS = ROOT / "toolchain/local/ext4"
SOURCE_FIELDS = {
    "system_b": ("system_base", "services_jar", "art_runs"),
    "system_ext_b": ("run", "earlier", "camera", "art", "pose_run"),
}


def _expect(row: dict, **fields: object) -> None:
    """Require the recipe's JSON types as well as values (false is not an exit code)."""
    require(isinstance(row, dict), "Expected a result.json object")
    for key, expected in fields.items():
        require(key in row and type(row[key]) is type(expected) and row[key] == expected,
                f"Missing or invalid result.json field {key}")


def _check_product(row: dict) -> None:
    # PRODUCT has no partition or readback flag. Bind its explicit stock-only input instead.
    _expect(row, status="bounded_recipe_passed_not_v365_release", input_sha256=product.SOURCE_SHA,
            inputs={"source": str(ROOT / "inputs/quest_pro_v74/partitions/quest_product.img"), "reference": None},
            exact_v365_match_claimed=False, security_configuration_changed=False, candidate_to_v365=None,
            source_to_candidate={"added": [], "removed": sorted(product.REMOVALS),
                                 "changed": {"/etc/build.prop": ["sha256", "size"]}})
    _expect(row["usb_adb_change"], stage_image_sha256=product.V2_IMAGE_SHA)
    _expect(row["geometry_change"], stage_image_sha256=product.TIMEWARP_IMAGE_SHA)


def _check_vendor(row: dict) -> None:
    _expect(row, status="exact_20261218_vendor_b_rebuilt", input_sha256=vendor.SOURCE_SHA,
            donor_sha256=vendor.DONOR_SHA, target_sha256=vendor.TARGET_SHA, candidate_to_reference=None,
            expected_changes=vendor.EXPECTED_CHANGES, stage_times_utc=vendor.STAGE_TIMES_UTC,
            source_to_candidate={"added": [], "removed": [], "changed": vendor.EXPECTED_CHANGES})
    pins = (vendor.STAGE1_IMAGE_SHA, vendor.STAGE2_IMAGE_SHA, vendor.STAGE3_IMAGE_SHA, vendor.TARGET_SHA)
    for stage, (name, time), pin in zip(row["stages"], vendor.STAGE_TIMES_UTC.items(), pins, strict=True):
        _expect(stage, name=name, time_utc=time, image_sha256=pin)


def _check_odm(row: dict, directory: Path) -> None:
    _expect(row, status="odm_b_built", target_bytes=odm.IMAGE_BYTES,
            inputs={"stock_odm_sha256": odm.STOCK_ODM_SHA, "quest_odm_sha256": odm.QUEST_ODM_SHA,
                    "quest_vendor_sha256": odm.QUEST_VENDOR_SHA, "quest_system_sha256": odm.QUEST_SYSTEM_SHA,
                    "vrx_persist_sha256": odm.VRX_PERSIST_SHA, "vndk_apex_sha256": odm.VNDK_SHA})
    # The recipe derives four component directories from its absolute output path.
    token = sha256(str(directory).encode()).hexdigest()[:10]
    local = directory.relative_to(ROOT).as_posix() + "/work/components"
    paths = {
        "apex": f"out/odm_apex/odm-b-{token}/com.meta.xr.apex",
        "clocks": f"out/odm/clocks-local-b-{token}/vrx-clocks-hal",
        "helper": f"out/odm/head-b-{token}/vrx-controller-head-helper",
        "session": f"out/odm/controller-session-local-b-{token}/vrx-controller-session",
        "qvr": f"{local}/qvr-pose/vrx-qvr-pose-probe",
        "ssc": f"{local}/ssc-imu-temperature/vrx-ssc-imu-temperature",
    }
    components = row["component_builds"]
    require(components.keys() == paths.keys(), "Unexpected component_builds inventory")
    for name, path in paths.items():
        item = components[name]
        require(item["path"] == path and type(item["bytes"]) is int and item["bytes"] > 0
                and re.fullmatch("[0-9a-f]{64}", item["sha256"]), f"Invalid component_builds: {name}")
    _expect(row["stages"][0], name="v7-base")
    _expect(row["stages"][-1], name="v335-v336-preserve")


def _check_system(row: dict) -> None:
    from recipes.images.system_b import build_system_b as system

    _expect(row, input_sha256=audit.SYSTEM_BASE_SHA,
            replacement_sha256={name: system.TARGETS[name] for name in system.ART_ORDER} | {"services.jar": system.JAR})
    for name, digest in (("V152", system.V152), ("V161", system.V161)):
        _expect(row["stages"][name], image_sha256=digest, e2fsck_exit=0, debugfs_exit=0)
    require(isinstance(row["art_runs"], list) and row["art_runs"], "Missing SYSTEM ART runs")
    require(all(isinstance(v, str) and v for v in (row["system_base"], row["services_jar"], *row["art_runs"])),
            "Missing SYSTEM source runs")


def _check_controller_tracking(row: dict, tree: dict) -> None:
    """Verify the installed service input, independently of the build receipt."""
    from recipes.images.system_b import build_system_b as system

    original = ROOT / "inputs/quest_pro_v74/filesystem/system" / system.TRACKING.lstrip("/")
    expected = system.tracking_config(original.read_bytes())
    _expect(row, tracking_config_sha256=sha256(expected).hexdigest())
    mode = row.get("adb_mode", "secure")
    require(mode in system.ADB_MODES, "Unknown ADB mode")
    pre_adb = row.get("pre_adb_sha256", row["candidate_sha256"])
    _expect(row["stages"]["tracking"], image_sha256=pre_adb, e2fsck_exit=0, debugfs_exit=0)
    if mode == "open-dev":
        _expect(row, adb_mode="open-dev")
        _expect(row["stages"]["open-dev"], image_sha256=row["candidate_sha256"],
                e2fsck_exit=0, debugfs_exit=0)
        require(pre_adb != row["candidate_sha256"], "Open-dev stage did not change SYSTEM")
    else:
        require(row.get("adb_mode") in (None, "secure"), "Unexpected secure ADB mode")
        require(pre_adb == row["candidate_sha256"], "Secure SYSTEM has a post-tracking stage")
        require("open-dev" not in row["stages"], "Secure SYSTEM contains an open-dev stage")
    _expect(tree["entries"][system.TRACKING], size=len(expected), mode="0o100644", uid=0, gid=0, links=1,
            sha256=sha256(expected).hexdigest(),
            xattrs=audit.digest_json([("security.selinux", system.TRACKING_ATTRS[3]["security.selinux"].hex())]))
    require(system.WATCHDOG not in tree["entries"], "Unexpected watchdog service")
    for key, path in system.PATHS.items():
        _expect(tree["entries"][path], sha256=row["replacement_sha256"][key])


def _check_adb_mode(row: dict, image: Path, tree: dict) -> None:
    """Verify the final SYSTEM properties, policy and trust file independently."""
    from recipes.images.system_b import build_system_b as system

    mode = row.get("adb_mode", "secure")
    with image.open("rb") as stream:
        volume = audit.Volume(stream)
        if mode == "open-dev":
            system.verify_open_dev_build_prop(volume.inode_at(system.BUILD_PROP).open().read())
            system.verify_open_dev_policy(volume.inode_at(system.POLICY).open().read())
            require(system.ADB_KEYS not in tree["entries"],
                    "Open-dev SYSTEM must not contain /adb_keys")
        elif mode == "secure":
            system.verify_secure_adb(volume)
            require(system.ADB_KEYS in tree["entries"],
                    "Secure SYSTEM is missing /adb_keys")
        else:
            raise ValueError("Unknown ADB mode")


def _check_system_ext(row: dict) -> None:
    from recipes.images.system_ext_b import build_system_ext_b as ext

    _expect(row, layout=ext.LAYOUT, debugfs_exit=0, assembly="final-members")
    _expect(row, source_file_count=60, prebuilt={})
    require(isinstance(row.get("pose_run"), str), "Missing PoseGateway source run")
    ext.sources.validate_tag(row["pose_run"])
    gateway = ext.sources.gateway(row["pose_run"])[ext.sources.POSE]
    _expect(row, pose_sha256=ext.base.sha256(gateway))
    _expect(row, input_sha256=ext.QUEST_SHA)
    require(all(isinstance(row[k], str) and row[k] for k in ("run", "earlier", "camera", "art")),
            "Missing SYSTEM_EXT source runs")


def check_receipt(partition: str, image: Path, row: dict, digest: str, size: int) -> None:
    """Validate the actual receipt schema and source pins for one build."""
    _expect(row, e2fsck_exit=0, deployable=False)
    require("error" not in row and row.get("partition", partition) == partition, "Wrong or failed recipe")
    for flag in ("device_access", "readback_used_as_build_input", "historical_binary_used_as_build_input",
                 "runtime_validated", "full_package_created"):
        require(row.get(flag, False) is False, f"Invalid provenance flag {flag}")
    if partition != "product_b":
        _expect(row, partition=partition, readback_used_as_build_input=False)
    if partition == "odm_b":
        _expect(row, image=image.name, bytes=size, sha256=digest, device_access=False)
    else:
        _expect(row, candidate_bytes=size, candidate_sha256=digest)
    if partition in ("system_b", "system_ext_b"):
        # These writers publish only on success and do not emit a status field.
        require("status" not in row, "Unexpected SYSTEM receipt status")
        _expect(row, device_access=False, historical_binary_used_as_build_input=False)
        if partition == "system_b":
            _check_system(row)
        else:
            _check_system_ext(row)
        return
    _expect(row, originals_unchanged=True, reference_compared=False)
    if partition in ("vendor_b", "odm_b"):
        _expect(row, full_package_created=False, reference_byte_equal=None)
    if partition == "odm_b":
        _check_odm(row, image.parent)
        return
    _expect(row, exact_20261218_B_base_expected=True, tail_unchanged=True, reference_sha256=None,
            tool_sha256=product.TOOLS, runtime_validated=False)
    if partition == "product_b":
        _check_product(row)
    else:
        _check_vendor(row)


def _check_source_runs(partition: str, left: dict, right: dict) -> None:
    """Compare like components across builds, including partially overlapping ART lists."""
    for field in SOURCE_FIELDS.get(partition, ()):
        # A unified build may reuse its own tag across fields. Windows run names ignore case.
        first = left[field] if field == "art_runs" else [left[field]]
        second = right[field] if field == "art_runs" else [right[field]]
        shared = set(map(str.casefold, first)).intersection(map(str.casefold, second))
        require(not shared, f"{partition}: reused {field} source run(s): {', '.join(sorted(shared))}")


def _output(partition: str, path: Path) -> Path:
    group, name = IMAGES[partition]
    path = ROOT / path
    image = path if path.name == name else path / name
    require(ROOT / "out" / group in image.parent.parents, f"Expected an output directory under out/{group}")
    for file in (image, image.with_name("result.json")):
        _regular_path(ROOT, file.relative_to(ROOT).as_posix())
        require(file.stat().st_nlink == 1, f"Expected a standalone file: {file.name}")
    return image


def _stamp(path: Path) -> tuple[int, ...]:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_nlink


def _verify_tools() -> None:
    for name, pin in product.TOOLS.items():
        if name != "debugfs.exe":
            require(product.sha256(TOOLS / name) == pin, f"Unexpected filesystem tool: {name}")


class LinearBase(audit.Window):
    """Expose authenticated linear spans in logical order without reading intervening data."""

    def __init__(self, source: BinaryIO, spans: list[dict], size: int) -> None:
        super().__init__(source, 0, size)
        self.spans = spans

    def readinto(self, dest: bytearray) -> int:
        """Fill one request even when it straddles noncontiguous physical ranges."""
        target = memoryview(dest)[:self.size - self.pos]
        done = 0
        for span in self.spans:
            if done == len(target):
                break
            offset = self.pos - span["logical_offset_bytes"]
            require(offset >= 0, "Gap in linear base")
            if offset >= span["bytes"]:
                continue
            count = min(span["bytes"] - offset, len(target) - done)
            self.source.seek(span["physical_offset_bytes"] + offset)
            require(self.source.readinto(target[done:done + count]) == count, "Short linear base read")
            self.pos += count
            done += count
        require(done == len(target), "Incomplete linear base")
        return done


def _reference(backup: BinaryIO, partition: str, pin: dict) -> tuple[audit.Volume, dict]:
    # In the pinned LP table only PRODUCT and ODM have fragmented linear bases.
    if partition not in ("product_b", "odm_b"):
        return audit.reference(backup, partition)

    live = _read_json(audit.DEFAULT_RECEIPT)["live"]
    require(live["evidence_type"] == audit.LIVE_TYPE and live["active_slot"] == "_b", "Slot identity")
    require(backup.seek(0, 2) == audit.EXPECTED_BYTES, "Unexpected manual super length")
    backup.seek(0)
    metadata = audit.inspect_stock_metadata(backup, audit.EXPECTED_BYTES)
    selected, cow = audit._choose(metadata, audit.TABLE_SHA, audit._slots(live["partition_size_bytes"], "_b"))
    spans = selected[partition]
    require(spans and all(span["type"] == "linear" for span in spans), "Expected a linear B base")
    digest, size, physical = audit._digest_extents(backup, spans)
    require(digest == pin["base_sha256"] and size == physical == pin["logical_bytes"], "B range identity")
    base = LinearBase(backup, spans, size)
    volume = audit.Volume(io.BufferedReader(base))
    require(audit.blocks(volume) * volume.block_size <= size, "Filesystem outside verified partition")
    return volume, {
        "sha256": digest, "bytes": size, "extents": spans,
        "cow_present": any(partition + suffix in cow for suffix in ("-cow", "_cow")),
    }


def _check_image(image: Path, base: BinaryIO, anchor: dict, expected: dict) -> dict:
    digest, size = audit.stream_sha(image)
    label = image.relative_to(ROOT).as_posix()
    with image.open("rb") as source:
        comparison = audit.compare_bytes(source, base, {"offset": 0, "bytes": anchor["bytes"]})
        require(comparison["matches_bytes"], f"{label}: base differs at byte {comparison['first_difference']}")
        require((digest, size) == (anchor["sha256"], anchor["bytes"]), f"{label}: base identity mismatch")
        source.seek(0)
        actual = audit.snapshot(audit.Volume(source))
        require(actual == expected, f"{label}: filesystem tree or shared-block owners differ")
    result = subprocess.run([str(TOOLS / "e2fsck.exe"), "-fn", str(image)], cwd=TOOLS,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=False)
    require(result.returncode == 0, f"{label}: e2fsck -fn returned {result.returncode}")
    return {
        "image": label, "result_json_verified": True, "bytes": size, "sha256": digest,
        "vs_reference": comparison, "matches_tree_and_sharing": True, "e2fsck_exit": result.returncode,
    }


def verify_pair(partition: str, first: Path, second: Path) -> dict:
    """Verify one pair serially, keeping just one candidate snapshot at a time."""
    left, right = _output(partition, first), _output(partition, second)
    require(not left.parent.samefile(right.parent), "Expected different output directories")
    receipts = [image.with_name("result.json") for image in (left, right)]
    require(not left.samefile(right) and not receipts[0].samefile(receipts[1]), "Duplicate image or receipt")
    before = {p: _stamp(p) for p in (left, right, *receipts)}
    pin = _read_json(ROOT / "tests/package_validation/readback_b_base_receipt.json")["partitions"][partition]
    size, digest = pin["logical_bytes"], pin["base_sha256"]
    rows = []
    for image, receipt in zip((left, right), receipts):
        require(image.stat().st_size == size, f"{image.parent.name}: wrong partition length")
        require(0 < receipt.stat().st_size <= 1024 * 1024, "Unexpected result.json length")
        try:
            row = _read_json(receipt)
            check_receipt(partition, image, row, digest, size)
            rows.append(row)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise ValueError(f"{image.parent.name}/result.json: {exc}") from exc

    _check_source_runs(partition, rows[0], rows[1])
    _verify_tools()
    with left.open("rb") as a, right.open("rb") as b:
        pair = audit.compare_bytes(a, b, {"offset": 0, "bytes": size})
        require(pair["matches_bytes"], f"Outputs differ at byte {pair['first_difference']}")

    before[audit.READBACK] = _stamp(audit.READBACK)
    with audit.READBACK.open("rb", buffering=0) as backup:
        volume, anchor = _reference(backup, partition, pin)
        require((anchor["sha256"], anchor["bytes"]) == (digest, size), "Manual base differs from receipt pin")
        expected = audit.snapshot(volume)
        # Volume.stream is already bounded to the partition, starting at logical byte zero.
        outputs = [_check_image(image, volume.stream, anchor, expected) for image in (left, right)]
    for path, stamp in before.items():
        require(_stamp(path) == stamp, f"Input changed during verification: {path.name}")
    return {
        "status": "verified", "partition": partition,
        **({"pose_gateway_source_builds": [row["pose_run"] for row in rows]}
           if partition == "system_ext_b" else {}),
        "scope": "2026-12-18 manual linear B base only", "cow_read": False, "runtime_validated": False,
        "reference": anchor, "reference_tree": {k: v for k, v in expected.items() if k not in ("entries", "owners")},
        "pair": pair, "outputs": outputs,
    }


def _check_panel(library: bytes, timing: dict) -> None:
    from src.odm.display.extract_panel_config import load_panel
    inputs = ROOT / "inputs/vrx_1154/partitions"
    panel = load_panel(inputs / "dtbo_a.img", inputs / "dtbo_b.img")
    _expect(timing, **panel.report())
    width, height, rate, pulse, back, front, *_ = panel.cells
    period = (10**9 + rate // 2) // rate
    expected = (width * 2, height, rate, pulse + back, height + pulse + back + front,
                period, period // 50)
    record = struct.pack("<8s7I", b"VRXDSI01", *expected)
    require(library.endswith(record) and library.count(b"VRXDSI01") == 1,
            "Embedded S1154 timing mismatch")
    # Re-link from source independently of the build directory and its receipt.
    sys.path.insert(0, str(ROOT / "src/odm/xr_apex"))
    try:
        import vrx_compositor_timing as compositor
    finally:
        sys.path.pop(0)
    ndk = ROOT / "toolchain/local/android-sdk/ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
    with tempfile.TemporaryDirectory(dir=ROOT / "out") as work:
        code = compositor.assemble(ndk, Path(work), 0xA128D0, panel)
    require(library[10_066_116:] == bytes(12) + code, "Unexpected compositor code or padding")


def _check_compositor(library: bytes, baseline: str) -> None:
    """Undo the display branches in memory and verify the rest of the XR runtime."""
    # v74 optics stage has a single appended code page, 2244 bytes used.
    require(len(library) >= 10_066_116, "Truncated VRX compositor")
    table, = struct.unpack_from("<Q", library, 32)
    require(table == 10_063_872, "Unexpected VRX compositor program table")
    segment = table + 4 * 56
    kind, flags, offset, address, _, size, memory, align = struct.unpack_from("<II6Q", library, segment)
    require((kind, flags, offset, address, align) == (1, 5, table, 0xA12000, 4096)
            and size == memory == len(library) - table and 2256 + 64 < size <= 4096,
            "Invalid VRX compositor code page")
    original = bytearray(library[:table + 2244])
    struct.pack_into("<QQ", original, segment + 32, 2244, 2244)
    for site, entry, instruction in ((0x4BC168, 0, 0x510412A8), (0x4BC340, 32, 0x51041113),
                                     (0x4C73A0, 64, 0xF9403F20), (0x4AD064, 28, 0x1E604008),
                                     (0x47D308, 24, 0x2A1F03E1), (0x47D670, 56, 0x1A9FA7E1)):
        branch, = struct.unpack_from("<I", library, site)
        require(branch == (0x14000000 | ((address + 2256 + entry - site) // 4)),
                f"Missing compositor timing branch at {site:#x}")
        struct.pack_into("<I", original, site, instruction)
    require(sha256(original).hexdigest() == baseline, "Unrelated VRX compositor changes")


def _check_current_ext_tree(ext, tree, row):
    """Verify installed sources, untouched stock paths and retained shared owners."""
    plan = ext.plan()
    art = row["art"]
    require(art.startswith("source-"), "Unexpected ART run name")
    ext.sources.validate_tag(art[7:])
    args = argparse.Namespace(**{key: row[key] for key in
                               ("run", "config_run", "controller_run", "imu_run", "earlier", "pose_run", "camera")})
    args.art = ROOT / "out/system_art" / art
    files = ext.collect(args, plan)
    for name, source in files.items():
        _expect(tree["entries"][name], sha256=ext.base.sha256(source))
    require(ext.base.sha256(ext.QUEST) == ext.QUEST_SHA, "Stock SYSTEM_EXT changed")
    with ext.QUEST.open("rb") as stream:
        stock = audit.snapshot(audit.Volume(stream))
    removed = set(plan["remove"] + plan["rmdir"])
    installed = set(plan["members"]) | {"/usr", "/usr/keylayout", ext.KEYLAYOUT}
    installed.add(ext.controller_models.APK)
    installed.add(ext.display_rotation.APK)
    installed.update(ext.controller_prompts.PATHS.values())
    original = stock["entries"]
    require(removed <= original.keys(), "Unexpected stock removal")
    require(tree["entries"].keys() == (original.keys() - removed) | installed, "Unexpected SYSTEM_EXT paths")
    parents = {(p.rsplit("/", 1)[0] or "/") for p in installed | removed}
    for name in original.keys() - removed - installed:
        saved = original[name].copy()
        actual = tree["entries"][name].copy()
        for field in ("times", "size", "links") if name in parents else ():
            saved.pop(field)
            actual.pop(field)
        if name in plan["inplace"]:
            saved["sha256"] = plan["inplace"][name]
        require(saved == actual, "Unexpected stock mutation: " + name)
    groups = [[pair for pair in group if pair[0] not in removed] for group in stock["owners"]]
    retained = sorted(group for group in groups if len(group) > 1)
    live = tree["owners"]
    require(retained == sorted(group for group in live if len(group) > 1), "Stock shared pages changed")


def verify_development(partition: str, paths: list[Path]) -> dict:
    """Validate a development build against its own receipt, without a device dump."""
    _verify_tools()
    outputs = []
    if partition == "system_b":
        from recipes.images.system_base.build_system_base import TARGET_BASE_BYTES as size
    elif partition == "system_ext_b":
        from recipes.images.system_ext_b.build_system_ext_b import SIZE as size
    else:
        size = {"odm_b": odm, "product_b": product, "vendor_b": vendor}[partition].IMAGE_BYTES
    images = [_output(partition, path) for path in paths]
    require(len(images) in (1, 2) and len(set(images)) == len(images), "Expected distinct builds")
    for image in images:
        receipt = image.with_name("result.json")
        before = _stamp(image), _stamp(receipt)
        row = _read_json(receipt)
        _expect(row, e2fsck_exit=0)
        require(not row.get("error") and row.get("partition", partition) == partition, "Wrong build receipt")
        digest, length = audit.stream_sha(image)
        prefix = "" if partition == "odm_b" else "candidate_"
        require(length == size, "Wrong partition length")
        _expect(row, **{prefix + "sha256": digest, prefix + "bytes": size})
        with image.open("rb") as stream:
            tree = audit.snapshot(audit.Volume(stream))
        if partition == "system_b":
            _check_system(row)
            _check_controller_tracking(row, tree)
            _check_adb_mode(row, image, tree)
        if partition == "odm_b":
            from recipes.images.odm_apex import build_xr_apex as xr
            _check_odm(row, image.parent)
            for name, path in odm.SERVICE_PATHS.items():
                service = row["component_builds"][name]
                _expect(tree["entries"][path], size=service["bytes"], sha256=service["sha256"],
                        mode="0o100755", uid=0, gid=0)
            timing = row["compositor_timing"]
            _expect(timing, baseline_sha256=xr.OPTICS_SERVER_SHA, mesh_sha256=xr.MESH_FINAL_SHA,
                    runtime_validated=False)
            path = "/apex/com.meta.xr.apex"
            _expect(tree["entries"][path], mode="0o100644", uid=0, gid=0, size=xr.FINAL_APEX_BYTES,
                    sha256=row["component_builds"]["apex"]["sha256"])
            with image.open("rb") as stream:
                apex = audit.Volume(stream).inode_at(path).open().read()
            with ZipFile(io.BytesIO(apex)) as archive:
                info = archive.getinfo("apex_payload.img")
                require(info.file_size == 69 * 1024 * 1024, "Unexpected XR APEX payload size")
                payload = audit.Volume(io.BufferedReader(io.BytesIO(archive.read(info))))
            mesh = payload.inode_at("/etc/vrx_distortion.bin").open().read()
            require(sha256(mesh).hexdigest() == timing["mesh_sha256"], "Unexpected VRX lens mesh")
            member = "/priv-app/VrDriver/lib/arm64/libvrruntimeservice.so"
            library = payload.inode_at(member).open().read()
            require(sha256(library).hexdigest() == timing["runtime_sha256"], "Unexpected XR runtime")
            _check_compositor(library, xr.OPTICS_SERVER_SHA)
            _check_panel(library, timing)
            from verify_controller_alignment import CLIENT, installed_frames
            frames = installed_frames(payload.inode_at(CLIENT).open().read())
        if partition == "product_b" and "slice_count_y" in row.get("geometry_change", {}):
            with image.open("rb") as stream:
                prop = audit.Volume(stream).inode_at("/etc/build.prop").open().read()
            _expect(row["geometry_change"], slice_count_y=1, viewport_width=4560,
                    properties_sha256=sha256(prop).hexdigest())
            settings = product.VRX_SETTINGS
            original = prop.replace(settings,
                                    b"ro.ovr.timewarpViewportWidth=3600").replace(
                                        b"persist.sys.usb.config=adb\n", b"persist.sys.usb.config=none\n")
            require(sha256(original).hexdigest() == product.PROP_SHA and product.vrx_properties(original) == prop,
                    "Unexpected PRODUCT timewarp or unrelated property change")
        if partition == "system_ext_b":
            require(all(key in row for key in ("controller_sha256", "camera_sha256",
                                               "keylayout_sha256", "config_run", "imu_run", "controller_models",
                                               "controller_prompts", "display_rotation")),
                    "Incomplete SYSTEM_EXT receipt")
            _expect(tree["entries"]["/bin/vrx-controller-scaffold"], sha256=row["controller_sha256"])
            from recipes.images.system_ext_b import build_system_ext_b as ext
            _check_system_ext(row)
            _check_current_ext_tree(ext, tree, row)
            with image.open("rb") as stream:
                volume = audit.Volume(stream)
                ext.geometry.verify_installed_profiles(volume.inode_at("/bin/vrx-controller-scaffold").open().read())
                ext.verify_stock_guardian(volume)
                models = ext.controller_models.verify(volume)
                prompts = ext.controller_prompts.verify(volume)
                rotation = ext.display_rotation.verify(volume)
            require(rotation == row["display_rotation"], "Display rotation overlay mismatch")
            _expect(tree["entries"][ext.display_rotation.APK], mode="0o100644", uid=0, gid=0,
                    sha256=rotation["sha256"], xattrs=tree["entries"]["/overlay/VrxXrcbPackageVisibility.apk"]["xattrs"])
            require(prompts == row["controller_prompts"], "Controller prompt overlay mismatch")
            for path, item in prompts.items():
                _expect(tree["entries"][path], mode="0o100644", uid=0, gid=0,
                        sha256=item["sha256"], xattrs=tree["entries"]["/overlay/VrxXrcbPackageVisibility.apk"]["xattrs"])
            require(models == row["controller_models"], "Controller model registration mismatch")
            _expect(tree["entries"][ext.controller_models.APK], mode="0o100644", uid=0, gid=0,
                    sha256=models["sha256"], xattrs=tree["entries"]["/overlay/VrxXrcbPackageVisibility.apk"]["xattrs"])
            for name, spec in ext.plan()["members"].items():
                entry = tree["entries"][name]
                label = f'u:object_r:{spec["label"]}:s0\0'.encode().hex()
                _expect(entry, uid=0, gid=spec["gid"], mode=spec["mode"],
                        xattrs=audit.digest_json([("security.selinux", label)]))
                if "sha256" in spec:
                    _expect(entry, sha256=spec["sha256"])
            _expect(tree["entries"]["/" + ext.sources.POSE], sha256=row["pose_sha256"])
            if "camera_sha256" in row:
                camera = ext.sources.private_camera(row["camera"])[ext.CAMERA[1:]]
                require(audit.stream_sha(camera)[0] == row["camera_sha256"], "Camera receipt mismatch")
                _expect(tree["entries"][ext.CAMERA], sha256=row["camera_sha256"])
            if "keylayout_sha256" in row:
                require(audit.stream_sha(ext.KEY_SOURCE)[0] == row["keylayout_sha256"], "GPIO source changed")
                _expect(tree["entries"][ext.KEYLAYOUT], mode="0o100644", uid=0, gid=0,
                        sha256=row["keylayout_sha256"])
        result = subprocess.run([str(TOOLS / "e2fsck.exe"), "-fn", str(image)], cwd=TOOLS,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
        require(result.returncode == 0, "Filesystem check failed")
        require(before == (_stamp(image), _stamp(receipt)), "Build changed during validation")
        outputs.append({"image": image.relative_to(ROOT).as_posix(), "sha256": digest, "bytes": size,
                        **({"controller_frames": frames} if partition == "odm_b" else {}),
                        "e2fsck_exit": 0, **{k: v for k, v in tree.items() if k not in ("entries", "owners")}})
    return {"partition": partition, "status": "offline_checks_passed", "runtime_validated": False,
            "outputs": outputs, "identical_images": None if len(images) == 1 else outputs[0]["sha256"] == outputs[1]["sha256"]}


def main(argv: list[str] | None = None) -> int:
    """Print one JSON report to stdout and fail closed on any check error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("partition", type=str.lower, choices=IMAGES)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path, nargs="?")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--development", action="store_true", help="Check current build (default)")
    modes.add_argument("--compare-readback", action="store_true", help="Explicit historical pair audit")
    args = parser.parse_args(argv)
    try:
        if not args.compare_readback:
            report = verify_development(args.partition, [args.first] + ([args.second] if args.second else []))
        else:
            require(args.second is not None, "Historical comparison needs two builds")
            report = verify_pair(args.partition, args.first, args.second)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "verification_failed", "partition": args.partition, "error": str(exc)}))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
