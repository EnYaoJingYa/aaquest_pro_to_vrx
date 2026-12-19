"""Verify two independent recipe outputs against the 2026-12-18 manual linear B base.

Pass a partition and two output directories (or their exact image paths).
Only the selected linear extents are compared. No COW merge or runtime claim.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]
import audit_system_trees as audit
from recipes.images.odm_b import build_odm_b as odm
from recipes.images.product import build_product as product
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
    "system_b": ("v2", "services_jar", "art_runs"),
    "system_ext_b": ("run", "earlier", "camera", "art"),
}


def _expect(row: dict, **fields: object) -> None:
    """Require the recipe's JSON types as well as values (false is not an exit code)."""
    require(isinstance(row, dict), "Expected a result.json object")
    for key, expected in fields.items():
        require(key in row and type(row[key]) is type(expected) and row[key] == expected,
                f"Missing or invalid result.json field {key}")


# Only these original receipts predate the move. The former root is a string
# for checking embedded path fields, never an input directory to open.
PRE_MOVE = PureWindowsPath("E:/Gao_Ji/ThinkReality_VRX/analysis_quest/rom_v74_vrx/aaquest_pro_to_vrx")
PRE_MOVE_PRODUCT = "5e061c2d8a15b36a0949e17f5c9d169441ce0107966380a4a67ed3e846454fd0"
PRE_MOVE_PINS = {
    "out/product/product-exact-b-test": PRE_MOVE_PRODUCT,
    "out/product/source-exact-b-second": PRE_MOVE_PRODUCT,
    "out/odm_b/build-a1": "60d6dda5970b47861871c8fffdaa65412d43a6ccf6f8be07c7d26c7b592cf507",
    "out/odm_b/build-a2": "e411e4246f5b2c2612014fc97be3a9aaffe0c1c8bdf7cd83437d6f4ff2b98052",
}


def _receipt_root(directory: Path, row: dict):
    relative = directory.relative_to(ROOT).as_posix()
    if relative in PRE_MOVE_PINS:
        canonical = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        if sha256(canonical).hexdigest() == PRE_MOVE_PINS[relative]:
            return PRE_MOVE
    return ROOT


def _check_product(row: dict, directory: Path | None = None) -> None:
    # PRODUCT has no partition or readback flag. Bind its explicit stock-only input instead.
    source_root = _receipt_root(directory, row) if directory else ROOT
    _expect(row, status="bounded_recipe_passed_not_v365_release", input_sha256=product.SOURCE_SHA,
            inputs={"source": str(source_root / "inputs/blobs/quest_pro_v74/quest_product.img"), "reference": None},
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
    _expect(row, status="exact_20261218_odm_b_rebuilt", target_bytes=odm.IMAGE_BYTES, target_sha256=odm.TARGET_SHA,
            inputs={"stock_odm_sha256": odm.STOCK_ODM_SHA, "quest_odm_sha256": odm.QUEST_ODM_SHA,
                    "quest_vendor_sha256": odm.QUEST_VENDOR_SHA, "quest_system_sha256": odm.QUEST_SYSTEM_SHA,
                    "vrx_persist_sha256": odm.VRX_PERSIST_SHA, "vndk_apex_sha256": odm.VNDK_SHA})
    # The recipe derives four component directories from its absolute output path.
    recorded_directory = _receipt_root(directory, row) / directory.relative_to(ROOT)
    token = sha256(str(recorded_directory).encode()).hexdigest()[:10]
    local = directory.relative_to(ROOT).as_posix() + "/work/components"
    paths = {
        "apex": f"out/odm_apex/odm-b-{token}/com.meta.xr.apex",
        "clocks": f"out/odm/clocks-local-b-{token}/vrx-clocks-hal",
        "helper": f"out/odm/head-b-{token}/vrx-controller-head-helper",
        "session": f"out/odm/controller-session-local-b-{token}/vrx-controller-session",
        "qvr": f"{local}/qvr-pose/vrx-qvr-pose-probe",
        "ssc": f"{local}/ssc-imu-temperature/vrx-ssc-imu-temperature",
    }
    _expect(row, component_builds={name: {"sha256": digest, "bytes": size, "path": paths[name]}
                                   for name, (digest, size) in odm.COMPONENT_SHA.items()})
    _expect(row["stages"][0], name="v7-base")
    _expect(row["stages"][-1], name="v335-v336-preserve")


def _check_system(row: dict) -> None:
    from recipes.images.system_b import build_system_b as system

    _expect(row, input_sha256=audit.V2,
            replacement_sha256={name: system.TARGETS[name] for name in system.ART_ORDER} | {"services.jar": system.JAR})
    for name, digest in (("V152", system.V152), ("V161", system.V161)):
        _expect(row["stages"][name], image_sha256=digest, e2fsck_exit=0, debugfs_exit=0)
    require(isinstance(row["art_runs"], list) and row["art_runs"], "Missing SYSTEM ART runs")
    require(all(isinstance(v, str) and v for v in (row["v2"], row["services_jar"], *row["art_runs"])),
            "Missing SYSTEM source runs")


def _check_system_ext(row: dict) -> None:
    from recipes.images.system_ext_b import build_system_ext_b as ext

    _expect(row, layout=ext.LAYOUT, debugfs_exit=0, superseded_built=sorted(ext.OLD))
    if "pose_run" in row:
        _expect(row, source_file_count=60, prebuilt={}, pose_sha256=ext.sources.POSE_PIN)
        ext.sources.validate_tag(row["pose_run"])
        ext.sources.gateway(row["pose_run"])
    else:
        # Legacy receipts remain readable, but cannot be counted as source builds.
        _expect(row, source_file_count=59, prebuilt={ext.sources.POSE: ext.sources.POSE_PIN})
        require("pose_sha256" not in row, "Mixed gateway provenance")
    for stage, pin in zip(row["base_stages"], ext.replay_base.STAGES, strict=True):
        _expect(stage, version=pin.version, sha256=pin.image_sha, debugfs=0, e2fsck=0)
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
        _check_product(row, image.parent)
    else:
        _check_vendor(row)


def _check_source_runs(partition: str, left: dict, right: dict) -> None:
    """Compare like components across builds, including partially overlapping ART lists."""
    if partition == "system_ext_b":
        require(("pose_run" in left) == ("pose_run" in right), "Mixed gateway provenance")
        if "pose_run" in left:
            require(left["pose_run"].casefold() != right["pose_run"].casefold(),
                    "system_ext_b: reused pose_run")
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
    pin = _read_json(ROOT / "tests/v365/readback_b_base_receipt.json")["partitions"][partition]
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
        **({"pose_gateway_source_builds": [row.get("pose_run") for row in rows]}
           if partition == "system_ext_b" else {}),
        "scope": "2026-12-18 manual linear B base only", "cow_read": False, "runtime_validated": False,
        "reference": anchor, "reference_tree": {k: v for k, v in expected.items() if k not in ("entries", "owners")},
        "pair": pair, "outputs": outputs,
    }


def main(argv: list[str] | None = None) -> int:
    """Print one JSON report to stdout and fail closed on any check error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("partition", type=str.lower, choices=IMAGES)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    args = parser.parse_args(argv)
    try:
        report = verify_pair(args.partition, args.first, args.second)
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "verification_failed", "partition": args.partition, "error": str(exc)}))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
