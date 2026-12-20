'''Build one ordinary VINTF graphics declaration and independently compare it.'''
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys
import xml.etree.ElementTree as ET

PROJECT = Path(__file__).resolve().parents[3]
RUNS = PROJECT / "out/system_composer"
QUEST = ("inputs/quest_pro_v74/partitions/quest_system.img", 1178271744,
         "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf")
VRX = ("inputs/vrx_1154/partitions/vrx_vendor_b.img", 874868736,
       "684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b")
PARTITION_PATH = "/system/etc/vintf/compatibility_matrix.device.xml"
FRAGMENT = "/etc/vintf/manifest/vendor.qti.hardware.display.composer-service.xml"
OUTPUT = "compatibility_matrix.device.xml"
STANDARD = "android.hardware.graphics.composer"
PRIVATE = "vendor.qti.hardware.display.composer"
OLD_RULE_SHA = "e0bc7d753a80adbd9f1d31c2b8c56aea495a9571bfc03b2c2704890629e3f762"
EXT4_HELPER = "src/system_recovery/build_stock_ui_subset.py"
EXT4_HELPER_SHA = "7d8b4850190f9d7200832105e06dc911ecf746da8d503610ef0a92fb627854cf"
REFERENCE_HELPER = "tests/package_validation/measure_readback_b_base.py"
REFERENCE_HELPER_SHA = "acff2ab9f3dedefef1a295270e85dcaa5529a4a9985761092758ac99cca72b6c"
MAX_XML = 200000
CHUNK = 1 << 20


def require(ok: bool, reason: str) -> None:
    '''Abort on an unexpected input instead of accepting a partial result.'''
    if not ok:
        raise ValueError(reason)


def check_path(path: Path) -> Path:
    '''Disallow reparse points and symlinks anywhere along the known filesystem path.'''
    for p in (path, *path.parents):
        try:
            info = p.lstat()
        except FileNotFoundError:
            continue
        require(not p.is_symlink() and not getattr(info, "st_file_attributes", 0) & 0x400,
                f"Linked path refused: {p.name}")
    return path


def regular(path: Path) -> Path:
    '''Allow only ordinary input files.'''
    require(stat.S_ISREG(check_path(path).lstat().st_mode), f"Expected a regular file: {path.name}")
    return path


def stream_sha(stream) -> str:
    '''Calculate a bounded-read SHA-256.'''
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(CHUNK), b""):
        h.update(block)
    return h.hexdigest()


def file_sha(path: Path) -> str:
    '''Hash one pinned file path.'''
    with regular(path).open("rb") as f:
        return stream_sha(f)


def file_generation(st) -> tuple[int, ...]:
    '''Use file identity/change fields, not access time.'''
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def loader(relative: str, digest: str, module: str):
    '''Read only the already reviewed helper at its approved revision.'''
    path = regular(PROJECT / relative)
    require(file_sha(path) == digest, f"Reviewed helper changed: {relative}")
    spec = importlib.util.spec_from_file_location(module, path)
    require(spec is not None and spec.loader is not None, "Helper unavailable")
    target = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(target)
    return target


def parse(data: bytes):
    '''Read XML without permitting a document type declaration.'''
    require(0 < len(data) <= MAX_XML and b"<!DOCTYPE" not in data.upper(), "Invalid scoped XML")
    return ET.fromstring(data, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True)))


def semantics(node):
    '''Canonical element fingerprint; formatting changes do not count as new content.'''
    return (node.tag, tuple(sorted(node.attrib.items())), (node.text or "").strip(),
            (node.tail or "").strip(), tuple(map(semantics, node)))


def panels(root, name: str):
    '''Return HAL entries with the exact graphics interface name.'''
    return [h for h in root.findall("hal") if h.findtext("name") == name]


def require_vrx_contract(fragment: bytes) -> None:
    '''Require evidence of the standard graphics interface on original VRX1154.'''
    selected = panels(parse(fragment), STANDARD)
    require(len(selected) == 1 and selected[0].findtext("version") == "2.3",
            "Original VRX standard Composer 2.3 declaration missing")
    require(any((i.findtext("name"), i.findtext("instance")) == ("IComposer", "default")
                for i in selected[0].findall("interface")), "Original VRX IComposer/default missing")


def adapt_graphics(original: bytes) -> bytes:
    '''Replay the historical ordinary Composer rule, never an old image or script.'''
    # Origin: build_boot_probe.py, adapt_matrix lines 29-47 at OLD_RULE_SHA.
    root = parse(original)
    private = panels(root, PRIVATE)
    require(len(private) == 1 and private[0].findtext("version") == "3.0"
            and private[0].get("optional") == "false" and not panels(root, STANDARD),
            "Unexpected original Quest graphics requirement")
    private[0].set("optional", "true")
    h = ET.SubElement(root, "hal", format="hidl", optional="false")
    ET.SubElement(h, "name").text = STANDARD
    ET.SubElement(h, "version").text = "2.3"
    i = ET.SubElement(h, "interface")
    ET.SubElement(i, "name").text = "IComposer"
    ET.SubElement(i, "instance").text = "default"
    ET.indent(root, space="    ")
    result = ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"

    # Undo only the approved two graphics edits and compare all other XML semantics.
    undo = parse(result)
    standard, private = panels(undo, STANDARD), panels(undo, PRIVATE)
    require(len(standard) == len(private) == 1 and private[0].get("optional") == "true",
            "Graphics transformation did not survive serialization")
    undo.remove(standard[0])
    private[0].set("optional", "false")
    require(semantics(undo) == semantics(parse(original)), "Non-graphics XML changed")
    return result


def inode_xml(volume, path: str) -> tuple[bytes, dict]:
    '''Read an explicitly named, bounded ordinary file and record its metadata.'''
    node = volume.inode_at(path)
    mode = int(getattr(node.i_mode, "value", node.i_mode))
    size = int(node.i_size)
    require(stat.S_ISREG(mode) and 0 < size <= MAX_XML, "Invalid file type or XML length")
    with node.open() as stream:
        data = stream.read(size + 1)
    require(len(data) == size, "Short scoped XML read")
    linux = node.osd2.linux2
    uid = int(node.i_uid) | (int(linux.l_i_uid_high) << 16)
    gid = int(node.i_gid) | (int(linux.l_i_gid_high) << 16)
    return data, {"bytes": size, "mode": mode & 0o777, "uid": uid, "gid": gid,
                  "sha256": hashlib.sha256(data).hexdigest()}


def stock_file(ext4, lock: tuple[str, int, str], member: str) -> tuple[bytes, dict]:
    '''Check exact pinned original bytes before reading a scoped member.'''
    path, size, expected = lock
    with regular(PROJECT / path).open("rb") as f:
        anchor = os.fstat(f.fileno())
        require(anchor.st_size == size and stream_sha(f) == expected, f"Original hash mismatch: {path}")
        f.seek(0)
        data, record = inode_xml(ext4.Volume(f), member)
        require(file_generation(os.fstat(f.fileno())) == file_generation(anchor), "Original changed during read")
        return data, record


def run_path(name: str, build: bool) -> Path:
    '''Constrain newly written results to a unique out/system_composer folder.'''
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name) is not None, "Invalid run identifier")
    path = check_path(RUNS / name)
    require(path.resolve().is_relative_to(PROJECT / "out"), "Run escaped project out")
    require(not path.exists() if build else path.is_dir(), "Unexpected run directory state")
    return path


def save(path: Path, report: dict) -> None:
    '''Create a fresh JSON report; previous results are not changed.'''
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(json.dumps(report, sort_keys=True), flush=True)


def build(run: Path) -> None:
    '''Build the independent graphics configuration with only two original inputs.'''
    ext4 = loader(EXT4_HELPER, EXT4_HELPER_SHA, "system_composer_ext4").load_ext4()
    vrx, vrx_record = stock_file(ext4, VRX, FRAGMENT)
    require_vrx_contract(vrx)
    quest, quest_record = stock_file(ext4, QUEST, PARTITION_PATH)
    require((quest_record["mode"], quest_record["uid"], quest_record["gid"]) == (0o644, 0, 0),
            "Unexpected original Quest metadata")
    candidate = adapt_graphics(quest)
    artifact_sha = hashlib.sha256(candidate).hexdigest()
    run.mkdir(parents=True, exist_ok=False)
    with (run / OUTPUT).open("xb") as stream:
        stream.write(candidate)
    require(file_sha(run / OUTPUT) == artifact_sha, "Saved graphics configuration digest mismatch")
    save(run / "build.json", {
        "status": "system_b_stock_composer_config_built",
        "component_file": OUTPUT, "entry": PARTITION_PATH, "bytes": len(candidate),
        "sha256": artifact_sha, "intended_mode": "0644", "intended_uid": 0, "intended_gid": 0,
        "quest_image_sha256": QUEST[2], "quest_matrix": quest_record, "vrx_vendor_sha256": VRX[2],
        "vrx_hardware_manifest": FRAGMENT, "vrx_hardware_manifest_sha256": vrx_record["sha256"],
        "historical_graphics_rule_sha256": OLD_RULE_SHA, "non_graphics_unchanged": True,
        "readback_used_as_build_input": False, "partition_image": False, "deployable": False,
    })


def verify(run: Path) -> bool:
    '''Verify one actual staged file on the approved manual B base and never create a candidate.'''
    artifact = regular(run / OUTPUT)
    with artifact.open("rb") as f:
        stage = f.read(MAX_XML + 1)
    parse(stage)
    helpers = loader(EXT4_HELPER, EXT4_HELPER_SHA, "system_composer_ext4")
    ext4 = helpers.load_ext4()
    sys.path.insert(0, str(PROJECT / "tests/package_validation"))
    r = loader(REFERENCE_HELPER, REFERENCE_HELPER_SHA, "system_composer_reference")
    manual = r._regular_path(PROJECT, r.READBACK)
    anchor = r._fingerprint(regular(manual).lstat())
    require(anchor[2] == r.EXPECTED_FILE_BYTES, "Unexpected manual readback size")
    evidence = r._read_json(r.DEFAULT_RECEIPT)["live"]
    require(evidence["evidence_type"] == r.LIVE_TYPE and evidence["active_slot"] == "_b",
            "Independent B receipt missing")
    sizes = r._slots(evidence["partition_size_bytes"], "_b")
    with manual.open("rb", buffering=0) as f:
        require(r._fingerprint(os.fstat(f.fileno())) == anchor, "Reference changed before open")
        tables = r.inspect_stock_metadata(f, anchor[2])
        extents, _ = r._choose(tables, helpers.B_TABLE_SHA, sizes)
        target, info = inode_xml(ext4.Volume(helpers.ExtentView(f, extents["system_b"], sizes["system_b"])),
                                 PARTITION_PATH)
        require(r._fingerprint(os.fstat(f.fileno())) == anchor, "Reference changed during verification")
    require(r._fingerprint(manual.lstat()) == anchor, "Reference changed after verification")
    require(file_sha(artifact) == hashlib.sha256(stage).hexdigest(), "Candidate changed during verification")
    same = stage == target and (info["mode"], info["uid"], info["gid"]) == (0o644, 0, 0)
    save(run / "compare-b-base.json", {
        "status": "allowlisted_system_b_composer_matches" if same else "allowlisted_system_b_composer_mismatch",
        "entry": PARTITION_PATH, "target": info, "staged_sha256": hashlib.sha256(stage).hexdigest(),
        "target_kind": "manual_readback_system_b_base_not_merged_runtime",
        "matches_entire_partition": False, "readback_used_as_build_input": False, "deployable": False,
    })
    return same


def main() -> int:
    '''Use separate build and reference verification entrypoints.'''
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build", "verify"))
    parser.add_argument("--run-name", required=True)
    a = parser.parse_args()
    try:
        run = run_path(a.run_name, build=a.mode == "build")
        if a.mode == "build":
            build(run)
            return 0
        return 0 if verify(run) else 1
    except (OSError, ValueError, ET.ParseError) as exc:
        print(json.dumps({"status": "system_b_composer_blocked", "reason": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
