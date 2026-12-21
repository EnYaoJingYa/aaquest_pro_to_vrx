"""Make an offline, searchable index from the local inventories and project locks."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import archive_vrx_firmware as vrx
import collect_research as research
import verify_factory_inputs as factory
import materialize_quest_ota as ota
from reference_files import DEVICES, LOCAL, digest, directory, ordinary, require

LOCK = ROOT / "manifests/references.lock.json"
PAGE = LOCAL / "INDEX.html"
TEMPLATE = ROOT / "reference/index.template.html"
XR = "com.meta.xr"


def read_doc(path: Path, pins: dict) -> dict:
    directory(path.parent, create=False)
    info = ordinary(path)
    require(info.st_nlink == 1, "Linked inventory")
    raw = path.read_bytes()
    pins[path.relative_to(ROOT).as_posix()] = hashlib.sha256(raw).hexdigest()
    return json.loads(raw, object_pairs_hook=factory.unique_fields)


def json_for_page(rows: list) -> str:
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def rows_and_lock(check_files: bool = False) -> tuple[list, dict]:
    pins, trees, selections, matches = {}, {}, {}, defaultdict(list)
    rows, paths, folders = [], set(), set()
    dynamic = {}
    for name in ("factory-systems.lock.json", "vrx-firmware-reference.lock.json", "local-inputs.lock.json"):
        read_doc(ROOT / "manifests" / name, pins)
    lock, parts = factory.factory_lock(), factory.partition_pins()
    q2 = read_doc(ota.Q2_LOCK, pins)

    def add(group: str, kind: str, label: str, path: Path, size: int, sha: str, note: str) -> None:
        rel = research.relative(path.relative_to(ROOT).as_posix())
        require((rel.parts[:2] == ("reference", "local") or (rel.parts[0] == "inputs" and rel.parts[1] in (*DEVICES, "vrx_1188") and rel.parts[2] in ("original", "partitions", "filesystem"))) and rel not in paths,
                f"Bad or duplicate index path: {rel}")
        require(size >= 0 and len(sha) == 64 and len(bytes.fromhex(sha)) == 32, "Invalid file identity")
        paths.add(rel)
        if check_files:
            if path.parent not in folders:
                directory(path.parent, create=False)
                folders.add(path.parent)
            info = ordinary(path)
            require(info.st_nlink == 1 and info.st_size == size and digest(path) == sha,
                    f"Local content differs: {rel}")
        rows.append([group, kind, label, "/".join(rel.parts[2:]) if rel.parts[0] == "reference"
                     else "../../" + rel.as_posix(), size, sha, note])

    debug_parts = read_doc(LOCAL / "vrx_1188/partitions.json", pins)
    for group in (*DEVICES, "vrx_1188"):
        base = LOCAL / group
        extra = {ota.Q3: ("odm_dlkm", "vendor_dlkm", XR), ota.PRO: (XR,), ota.Q2: (XR,)}
        for part in (*factory.raw.DYNAMIC, *extra.get(group, ())):
            doc = read_doc(base / "inventory" / (part + ".json"), pins)
            require(doc["device"] == group and doc["partition"] == part, "Wrong partition index")
            image = ROOT / research.relative(doc["image"])
            if part == XR:
                require(image == factory.BLOBS / group / "partitions/apex/com.meta.xr/apex_payload.img", "Unexpected APEX path")
                origin = "原厂 odm/apex/com.meta.xr.apex"
            elif group == "vrx_1188":
                filename = f"vrx_{part}_a.img"
                require(image == factory.BLOBS / group / "partitions" / filename, "Wrong S1188 partition path")
                pin = debug_parts[filename]
                require((doc["image_sha256"], doc["image_bytes"]) == (pin["sha256"], pin["bytes"]),
                        "Unrecognized S1188 partition")
                origin = "S1188 userdebug / A 调试参考"
            elif group == ota.Q2:
                require(image == factory.BLOBS / group / "partitions" / f"quest2_{part}.img",
                        "Wrong Quest 2 image path")
                pin = q2["quest2_partitions"][part]
                require((doc["image_sha256"], doc["image_bytes"]) == (pin["sha256"], pin["bytes"]),
                        "Unrecognized Quest 2 image")
                dynamic[group, part] = image
                origin = ota.CATALOG[group][2]
            elif part in ("odm_dlkm", "vendor_dlkm"):
                require(image == factory.BLOBS / group / "partitions" / (part + ".img"), "Unexpected DLKM path")
                pin = lock["quest3_dlkm"][part]
                require((doc["image_sha256"], doc["image_bytes"]) == (pin["sha256"], pin["bytes"]),
                        "Unrecognized Quest 3 DLKM image")
                dynamic[group, part] = image
                origin = factory.QUEST[group][2]
            else:
                filename = ("vrx_" + part + "_b" if group == "vrx_1154" else
                            ("quest3_" if group == ota.Q3 else "quest_") + part) + ".img"
                require(image == factory.BLOBS / group / "partitions" / filename, "Wrong raw image path")
                pin = lock["quest3_partitions"][part] if group == ota.Q3 else parts[group + "/partitions/" + filename]
                require((doc["image_sha256"], doc["image_bytes"]) == (pin["sha256"], pin["bytes"]),
                        "Unrecognized stock image")
                dynamic[group, part] = image
                origin = "1154 原始 super / B 基础层" if group == "vrx_1154" else factory.QUEST[group][2]
            add(group, "分区", image.name, image, doc["image_bytes"], doc["image_sha256"], origin)
            files = [x for x in doc["entries"] if x["type"] == "file"]
            require(len(files) == doc["files"] and sum(x["size"] for x in files) == doc["bytes"],
                    "Incorrect tree inventory counts")
            trees[group + "/" + part] = {k: doc[k] for k in ("files", "bytes", "symlinks", "renamed")}
            for entry in files:
                path = factory.BLOBS / group / "filesystem" / part / research.relative(entry["local"])
                name = part + entry["path"]
                add(group, "原厂文件", name, path, entry["size"], entry["sha256"], image.name)
                if entry["size"] >= 128:
                    matches[entry["sha256"]].append(group + "/" + name)

    systems = read_doc(LOCAL / "quest-ota-manifest.json", pins)["systems"]
    require(set(systems) == set(factory.QUEST), "Wrong OTA set")
    reference = read_doc(LOCAL / ota.Q2 / "ota.json", pins)["systems"]
    require(set(reference) == {ota.Q2}, "Wrong Quest 2 reference set")
    systems.update(reference)
    for group, data in systems.items():
        device, build, archive = ota.CATALOG[group]
        require((data["device"], data["incremental"]) == (device, build), "Wrong OTA build")
        image = factory.BLOBS / group / "original" / archive
        pins_for_device = q2 if group == ota.Q2 else lock
        pin = pins_for_device["originals"][group + "/original/" + archive]
        add(group, "原包", archive, image, pin["bytes"], pin["sha256"], data["device"])
        require({x["member"] for x in data["members"]} == set(ota.MEMBERS), "Incomplete ZIP inventory")
        require({x["name"] for x in data["partitions"]} == ota.FIRMWARE[group] | set(factory.raw.DYNAMIC),
                "Incomplete partition inventory")
        for item in data["members"]:
            path = factory.BLOBS / group / "original/ota" / research.relative(item["member"])
            require(path == ROOT / research.relative(item["path"]), "Wrong OTA member")
            add(group, "拆包", item["member"], path, item["bytes"], item["sha256"], archive)
        for item in data["partitions"]:
            path = ROOT / research.relative(item["path"])
            name = item["name"]
            if (group, name) in dynamic:
                require(path == dynamic[group, name], "Mismatched dynamic partition")
                continue
            require(path == factory.BLOBS / group / "partitions" / (name + ".img"), "Incorrect firmware location")
            add(group, "固件", path.name, path, item["bytes"], item["sha256"], archive)

    group = "vrx_1154"
    pin = lock["originals"][factory.SUPER]
    add(group, "原包", "super.img", factory.BLOBS / factory.SUPER, pin["bytes"], pin["sha256"], lock["vrx_readback"])
    for label, pin in factory.stock_firmware().items():
        path = (factory.BLOBS / factory.SUPER).parent / (label + ".img")
        add(group, "固件", path.name, path, pin["bytes"], pin["sha256"], lock["vrx_readback"])
    firmware = read_doc(vrx.LOCK, pins)
    require(set(firmware["files"]) == set(vrx.NAMES), "Incomplete VRX firmware")
    for name, pin in firmware["files"].items():
        add(group, "固件" if name.endswith(".img") else "布局", name, vrx.location(name),
            pin["bytes"], pin["sha256"], lock["vrx_readback"])

    exact = 0
    sources = set()
    stock_links = {}
    for indexed in rows:
        if indexed[1] == "原厂文件" and indexed[4] >= 128:
            stock_links.setdefault((indexed[4], indexed[5]), indexed[3])
    for label in research.SELECTIONS:
        groups, pin = research.groups(label)
        doc = read_doc(research.inventory(label), pins)
        require(doc["selection_sha256"] == pin and doc["selection"] == label
                and doc["files"] == len(doc["entries"]) and doc["bytes"] == sum(x["bytes"] for x in doc["entries"]),
                "Wrong historical selection")
        selections[label] = {"groups": len(groups), "files": doc["files"], "bytes": doc["bytes"],
                             "selection_sha256": pin}
        for row in doc["entries"]:
            group = groups[row["group"]]
            local = research.relative(row["local"])
            src = research.relative(row["source"])
            require(group["origin"] == row["origin"] and local.parts[:2] == (group["origin"], "reverse")
                    and src.is_relative_to(research.relative(group["path"])) and src not in sources,
                    "Duplicate historical source or inconsistent provenance")
            sources.add(src)
            note = group["note"]
            hits = matches.get(row["sha256"], [])
            if hits:
                exact += 1
                note += " · 同字节文件 " + "，".join(hits[:3])
                if len(hits) > 3:
                    note += f" 等 {len(hits)} 处"
            add(group["origin"], "历史研究", row["source"], LOCAL / local, row["bytes"], row["sha256"], note)
            link = stock_links.get((row["bytes"], row["sha256"]))
            if link:
                rows[-1][3] = link
                rows[-1][6] += " · 链接指向原厂文件"

    rows.sort(key=lambda row: (row[0], row[1], row[2]))
    stats = {"schema": 1, "inventory_sha256": pins, "trees": trees, "research": selections,
             "stock_content_matches_min128": exact, "kinds": dict(Counter(row[1] for row in rows)),
             "files": len(rows), "bytes": sum(row[4] for row in rows)}
    return rows, stats


def render(rows: list) -> None:
    text = TEMPLATE.read_text("utf-8")
    require(text.count("__LOCAL_ROWS__") == 1, "Invalid HTML template")
    if os.path.lexists(PAGE):
        require(ordinary(PAGE).st_nlink == 1, "Non-regular index")
        with PAGE.open("rb") as old:
            require(old.readline() == b"<!doctype html><!-- vrx-reference-index -->\n", "Unknown index file")
    with tempfile.NamedTemporaryFile(dir=LOCAL, delete=False) as out:
        out.write(text.replace("__LOCAL_ROWS__", json_for_page(rows)).encode("utf-8"))
    os.replace(out.name, PAGE)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="Create the initial lock, never replace a lock")
    parser.add_argument("--check-files", action="store_true", help="Rehash all indexed files in this project")
    parser.add_argument("--no-html", action="store_true", help="Check only, leave the local page untouched")
    args = parser.parse_args()
    rows, stats = rows_and_lock(args.check_files)
    if args.record:
        with LOCK.open("x", encoding="utf-8", newline="\n") as out:
            json.dump(stats, out, ensure_ascii=False, sort_keys=True, indent=2)
            out.write("\n")
    require(json.loads(LOCK.read_text("utf-8")) == stats, "Inventories do not match the reviewed reference lock")
    if not args.no_html:
        render(rows)
    print(json.dumps({k: v for k, v in stats.items() if k not in ("trees", "inventory_sha256")}))


if __name__ == "__main__":
    main()
