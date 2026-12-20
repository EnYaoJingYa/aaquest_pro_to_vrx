"""Build one stock-geometry Virtual A/B super from a fresh source run."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests/super_layout_recovery")]
import archive_vrx_firmware as archive
import replay_stock_super_metadata as lp
import verify_factory_inputs as factory
from build_sources import validate_tag
from verify_b_image_pair import IMAGES, verify_development

MIB = 1 << 20


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * MIB), b""):
            h.update(block)
    return h.hexdigest()


def layout_for(template, slot, sizes):
    require(slot in ("a", "b"), "Select exactly one populated slot per super")
    require(set(sizes) == set(IMAGES), "Missing or unexpected logical partition")
    layout = deepcopy(template)
    device, = layout["backing_devices"]
    alignment = device["alignment_bytes"]
    offset = device["first_logical_sector"] * 512
    require(alignment == MIB and offset == MIB, "Unexpected geometry")
    group = next(g for g in layout["groups"] if g["name"] == "qti_dynamic_partitions_" + slot)
    require(sum(sizes.values()) <= group["maximum_bytes"], "Group capacity exceeded")
    used = set()
    for part in layout["logical_partitions"]:
        key = part["name"][:-1] + "b"
        size = sizes[key] if part["name"].endswith("_" + slot) else 0
        part.update(bytes=size, extents=[])
        if size:
            require(size > 0 and size % 4096 == 0 and part["group"] == group["name"], "Bad partition")
            offset = (offset + alignment - 1) // alignment * alignment
            require(offset + size <= device["bytes"], "Physical super overflow")
            part["extents"].append(dict(type="linear", bytes=size, logical_offset_bytes=0,
                                        backing_device="super", physical_offset_bytes=offset))
            used.add(key)
            offset += size
    require(used == set(sizes), "Incomplete slot")
    return layout


def build_super(path, slot, stock, info, images):
    original = info["layouts_by_metadata_index"][0]
    require(original["metadata_tables_sha256"] == lp.STOCK_TABLE_A, "Stock table mismatch")
    layout = layout_for(original, slot, {k: p.stat().st_size for k, p in images.items()})
    with stock.open("rb") as source:
        geometry = source.read(lp.METADATA_START)
        header = source.read(256)
    capacity = info["metadata_copy_max_bytes"]
    record = lp.encode_record(layout, header, capacity)
    with path.open("xb") as output:
        output.write(geometry)
        for _ in range(2 * info["metadata_slots"]):
            output.write(record.ljust(capacity, b"\0"))
        for part in layout["logical_partitions"]:
            if part["bytes"]:
                output.seek(part["extents"][0]["physical_offset_bytes"])
                with images[part["name"][:-1] + "b"].open("rb") as stream:
                    shutil.copyfileobj(stream, output, 4 * MIB)
        output.truncate(lp.STOCK_SIZE)
    with path.open("rb") as stream:
        actual = lp.inspect_stock_metadata(stream, path.stat().st_size)
        for row in actual["layouts_by_metadata_index"]:
            require(row["primary_backup_identical"] and row["logical_partitions"] == layout["logical_partitions"],
                    "Metadata did not round-trip")
        for part in actual["layouts_by_metadata_index"][0]["logical_partitions"]:
            if not part["bytes"]:
                continue
            stream.seek(part["extents"][0]["physical_offset_bytes"])
            with images[part["name"][:-1] + "b"].open("rb") as source:
                for block in iter(lambda: source.read(4 * MIB), b""):
                    require(stream.read(len(block)) == block, "Embedded image differs")
    return {"sha256": digest(path), "bytes": path.stat().st_size, "partitions": layout["logical_partitions"]}


def generated_image(tag, key):
    """Bind packaging to this build's receipt, independently of the old B baseline."""
    folder, filename = IMAGES[key]
    directory = ROOT / "out" / folder / ("source-" + tag)
    source = directory / filename
    receipt = directory / "result.json"
    for path in (source, receipt):
        require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1,
                "Expected a standalone build file")
    row = json.loads(receipt.read_text("utf8"))
    require(row.get("partition", key) == key and row.get("e2fsck_exit") == 0
            and not row.get("error") and not row.get("readback_used_as_build_input")
            and not row.get("historical_binary_used_as_build_input"), "Invalid build receipt")
    prefix = "" if key == "odm_b" else "candidate_"
    expected, size = row[prefix + "sha256"], row[prefix + "bytes"]
    require(source.stat().st_size == size and digest(source) == expected, "Bad input " + key)
    if key == "odm_b":
        # The standalone export and all super/firmware paths must use the same
        # signed runtime, panel record and optics checks as the ODM lane.
        verified = verify_development(key, [directory])
        require(verified["outputs"][0]["sha256"] == expected, "ODM verification changed")
    return source, expected, size


def export_image(tag, name):
    """Publish one logical image or one pinned stock partition for development."""
    validate_tag(tag)
    out = ROOT / "out"
    dest = out / "images" / tag / name
    require(dest.resolve() == dest and not dest.exists(), "Choose a fresh output")
    logical = {key[:-1] + slot + ".img": key for key in IMAGES for slot in "ab"}
    logical.update({key[:-2] + ".img": key for key in IMAGES})
    stock_items = {item.label + ".img": item for item in factory.stock.manifest_inventory()}
    if name in logical:
        source, expected, size = generated_image(tag, logical[name])
    elif name in stock_items:
        item = stock_items[name]
        source = factory.stock.stock.STOCK_DIR / name
        expected, size = item.sha256, item.size
    else:
        require(name in archive.NAMES and name.endswith(".img"), "Unknown firmware image")
        pin = json.loads(archive.LOCK.read_text("utf8"))["files"][name]
        source = archive.location(name)
        expected, size = pin["sha256"], pin["bytes"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        candidate = Path(tmp) / name
        shutil.copyfile(source, candidate)
        require(candidate.stat().st_size == size and digest(candidate) == expected, "Image identity mismatch")
        candidate.rename(dest)
    return dest


def program_files(images):
    """Select exact original sector ranges, excluding GPT and device-specific data."""
    from xml.etree import ElementTree as xml

    seen = set()
    files = {}
    for lun in range(6):
        doc = xml.Element("data")
        occupied = []
        template = archive.location(f"rawprogram{lun}.xml")
        for node in xml.parse(template).findall("program"):
            name = node.get("filename")
            if name not in images:
                continue
            start = int(node.attrib["start_sector"])
            sectors = int(node.attrib["num_partition_sectors"])
            require(name not in seen and int(node.attrib["physical_partition_number"]) == lun
                    and node.attrib["label"] + ".img" == name
                    and node.attrib["sparse"] == "false" and int(node.attrib["file_sector_offset"]) == 0
                    and int(node.attrib["SECTOR_SIZE_IN_BYTES"]) == 4096
                    and sectors * 4096 == images[name]["bytes"] and start > 0, "Bad stock mapping " + name)
            require(all(start >= right or start + sectors <= left for left, right in occupied),
                    "Overlapping stock ranges")
            occupied.append((start, start + sectors))
            seen.add(name)
            doc.append(node)
        if len(doc):
            xml.indent(doc)
            files[template.name] = xml.tostring(doc, encoding="utf-8", xml_declaration=True)
    require(seen == set(images), "Unmapped partition")
    return files


def build(tag, slot, firmware, *, include_stock=False):
    require(not include_stock or firmware, "Stock export requires a firmware build")
    validate_tag(tag)
    out = ROOT / "out"
    dest = out / "firmware" / tag
    require(not dest.exists() and dest.parent.resolve() == dest.parent, "Use a fresh output")
    stock = factory.BLOBS / factory.SUPER
    stock_pin = factory.factory_lock()["originals"][factory.SUPER]
    factory.verify_file(stock, stock_pin)
    original = factory.partition_pins()
    with stock.open("rb") as source:
        info = lp.inspect_stock_metadata(source, lp.STOCK_SIZE)
    images = {}
    logical = {}
    for key in IMAGES:
        path, sha, size = generated_image(tag, key)
        images[key] = path
        baseline = original[f"vrx_1154/partitions/vrx_{key}.img"]
        logical[key[:-1] + slot] = dict(bytes=size, sha256=sha, stock_sha256=baseline["sha256"],
                                        changed=sha != baseline["sha256"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    report = dict(run=tag, mode="virtual_ab", populated_slot=slot, empty_update_slot="a" if slot == "b" else "b",
                  flash_ready=False, boot_verified=False, avb_compatibility_verified=False,
                  logical_partitions=logical, stock_partitions={}, super_images={})
    report.update(export_mode="super_only" if not firmware else "all" if include_stock else "changed",
                  baseline="vrx_1154", skipped_unchanged=[])
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        work = Path(temp) / "package"
        work.mkdir()
        if include_stock:
            stock_dir = work
            archive.archive(False)
            pins = json.loads(archive.LOCK.read_text("utf8"))["files"]
            for name in archive.NAMES:
                if name.endswith(".img"):
                    shutil.copyfile(archive.location(name), stock_dir / name)
                    factory.verify_file(stock_dir / name, pins[name])
                    report["stock_partitions"][name] = pins[name]
            for item in factory.stock.manifest_inventory():
                name = item.label + ".img"
                factory.stock.copy_verified(factory.stock.stock.STOCK_DIR / name, stock_dir / name, item)
                report["stock_partitions"][name] = dict(bytes=item.size, sha256=item.sha256)
            require(len(report["stock_partitions"]) == 56, "Incomplete stock inventory")
        with tempfile.TemporaryDirectory(dir=temp) as scratch:
            candidate = Path(scratch) / "super.img"
            assembled = build_super(candidate, slot, stock, info, images)
            changed = assembled["sha256"] != stock_pin["sha256"]
            assembled.update(stock_sha256=stock_pin["sha256"], changed=changed)
            if changed or include_stock or not firmware:
                candidate.rename(work / "super.img")
                report["super_images"]["super.img"] = assembled
            else:
                report["skipped_unchanged"].append("super.img")
        for key, path in images.items():
            require(digest(path) == logical[key[:-1] + slot]["sha256"], "Input changed during assembly")
        if include_stock:
            program_files(report["stock_partitions"] | report["super_images"])
        if firmware:
            for key, path in images.items():
                name = key[:-2] + ".img"
                pin = logical[key[:-1] + slot]
                if not include_stock and not pin["changed"]:
                    report["skipped_unchanged"].append(name)
                    continue
                shutil.copyfile(path, work / name)
                require(digest(work / name) == pin["sha256"], "Export differs " + name)
                pin["file"] = name
        report["exported_images"] = sorted(p.name for p in work.glob("*.img"))
        (work / "manifest.json").write_text(json.dumps(report, indent=2), encoding="utf8")
        work.rename(dest)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", required=True)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--target", choices=["firmware", "firmware-stock", "super-a", "super-b"])
    selection.add_argument("--image")
    args = parser.parse_args()
    if args.image:
        print(export_image(args.run_name, args.image))
        sys.exit(0)
    full = args.target in ("firmware", "firmware-stock")
    print(build(args.run_name, "b" if full else args.target[-1], full,
                include_stock=args.target == "firmware-stock"))
