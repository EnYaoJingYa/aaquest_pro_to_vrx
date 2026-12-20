'''Two ordinary SYSTEM_B members from only pinned original project inputs.'''
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tarfile

PROJECT = Path(__file__).resolve().parents[3]
RUNS = PROJECT / "out/system_overlay"
ARCHIVE = "system-b-ordinary-overlay.tar"
MANIFEST = "manifest.json"
APEX_RECIPE = ("recipes/images/system_vndk/build_system_vndk.py",
               "8ef9b29b18501edbe8918b9febccaafaeeb00aafdb8e13ab273fcf6b795048f5")
XML_RECIPE = ("recipes/images/system_composer/build_system_composer.py",
              "ea27b5ca6d18675327cc7e00806452cc058ea760e7dedc4e29da13e956f78b9f")
APEX = "system/apex/com.android.vndk.v30.apex"
XML = "system/etc/vintf/compatibility_matrix.device.xml"
PATHS = (APEX, XML)
APEX_BYTES = 114774647
MAX_XML = 200000
CHUNK = 1 << 20


def require(ok: bool, reason: str) -> None:
    '''Refuse a partial or out-of-scope input.'''
    if not ok:
        raise ValueError(reason)


def safe_path(path: Path) -> Path:
    '''Reject linked output and input paths.'''
    for p in (path, *path.parents):
        try:
            st = p.lstat()
        except FileNotFoundError:
            continue
        require(not p.is_symlink() and not getattr(st, "st_file_attributes", 0) & 0x400,
                f"Linked path refused: {p.name}")
    return path


def regular(path: Path) -> Path:
    '''Require an ordinary filesystem input.'''
    require(stat.S_ISREG(safe_path(path).lstat().st_mode), f"Expected file: {path.name}")
    return path


def sha(f) -> str:
    '''Calculate SHA-256 in bounded reads.'''
    h = hashlib.sha256()
    for block in iter(lambda: f.read(CHUNK), b""):
        h.update(block)
    return h.hexdigest()


def file_sha(path: Path) -> str:
    '''Hash an ordinary file.'''
    with regular(path).open("rb") as stream:
        return sha(stream)


def source_component(exact: tuple[str, str], key: str):
    '''Load only the reviewed source recipe from the pinned file revision.'''
    name, expected = exact
    path = regular(PROJECT / name)
    require(file_sha(path) == expected, f"Component source revision mismatch: {name}")
    spec = importlib.util.spec_from_file_location(key, path)
    require(spec is not None and spec.loader is not None, "Component source unavailable")
    component = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(component)
    return component


def run_path(name: str, new: bool) -> Path:
    '''Select a bounded fresh output or existing audited run folder.'''
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name) is not None, "Run ID out of scope")
    p = safe_path(RUNS / name)
    require(p.resolve().is_relative_to(PROJECT / "out"), "Run path escaped project out")
    require(not p.exists() if new else p.is_dir(), "Unexpected run directory state")
    return p


def entry_for(name: str, length: int) -> tarfile.TarInfo:
    '''Set the intended ext4 file metadata without importing host values.'''
    result = tarfile.TarInfo(name)
    result.size, result.mode = length, 0o644
    result.uid = result.gid = result.mtime = 0
    return result


def metadata(size: int, digest: str) -> dict:
    '''Retain only the supported file metadata contract.'''
    return {"bytes": size, "mode": 0o644, "uid": 0, "gid": 0, "sha256": digest}


def inspect_archive(path: Path) -> dict:
    '''Reopen the tar and verify exactly two regular members in canonical order.'''
    size = regular(path).stat().st_size
    require(APEX_BYTES < size <= APEX_BYTES + MAX_XML + 20480, "Unsafe archive length")
    found = {}
    with tarfile.open(path, "r:") as tar:
        all_items = tar.getmembers()
        require([i.name for i in all_items] == list(PATHS), "Tar allowlist/order mismatch")
        for i in all_items:
            require(i.isfile() and not i.pax_headers and not i.linkname and
                    (i.mode, i.uid, i.gid, i.mtime) == (0o644, 0, 0, 0), "Tar file metadata changed")
            require(i.size == APEX_BYTES if i.name == APEX else 0 < i.size <= MAX_XML,
                    "Unexpected member size")
            content = tar.extractfile(i)
            require(content is not None, "Expected archive member unreadable")
            with content:
                found[i.name] = metadata(i.size, sha(content))
    return found


def write_new(path: Path, payload: dict) -> None:
    '''Write a canonical new manifest or verification receipt.'''
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\n")
    print(json.dumps(payload, sort_keys=True), flush=True)


def build(run: Path) -> None:
    '''Build fresh in-process from the pinned Quest, VRX and portable VNDK input.'''
    v = source_component(APEX_RECIPE, "overlay_original_vndk")
    c = source_component(XML_RECIPE, "overlay_original_composer")
    require(v.NAME == APEX and v.SIZE == APEX_BYTES and c.PARTITION_PATH == "/" + XML,
            "Checked component paths do not match strict overlay allowlist")
    reader = c.loader(c.EXT4_HELPER, c.EXT4_HELPER_SHA, "overlay_pinned_ext4").load_ext4()

    fragment, vrx_meta = c.stock_file(reader, c.VRX, c.FRAGMENT)
    c.require_vrx_contract(fragment)
    donor, donor_meta = c.stock_file(reader, c.QUEST, c.PARTITION_PATH)
    require((donor_meta["mode"], donor_meta["uid"], donor_meta["gid"]) == (0o644, 0, 0),
            "Original Quest composer metadata does not match staging approach")
    xml = c.adapt_graphics(donor)
    expect_xml = metadata(len(xml), hashlib.sha256(xml).hexdigest())

    source, kind = v.source_path()
    require(kind == "portable_locked_gsi_apex" and source == v.PORTABLE,
            "Portable project-local pinned VNDK APEX required")
    with regular(source).open("rb") as f:
        source_state = os.fstat(f.fileno())
        require(source_state.st_size == APEX_BYTES and sha(f) == v.DIGEST,
                "Portable original GSI APEX not pinned")
        f.seek(0)
        run.mkdir(parents=True, exist_ok=False)
        tar_path = run / ARCHIVE
        with tarfile.open(tar_path, "x", format=tarfile.USTAR_FORMAT) as tar:
            tar.addfile(entry_for(APEX, APEX_BYTES), f)
            tar.addfile(entry_for(XML, len(xml)), io.BytesIO(xml))
        require(v.generation(os.fstat(f.fileno())) == v.generation(source_state),
                "Original GSI input changed during reading")
    measured = inspect_archive(tar_path)
    require(measured == {APEX: metadata(APEX_BYTES, v.DIGEST), XML: expect_xml},
            "Saved components do not match the fresh construction")
    write_new(run / MANIFEST, {
        "status": "system_b_ordinary_overlay_built", "archive": ARCHIVE,
        "archive_sha256": file_sha(tar_path), "archive_bytes": tar_path.stat().st_size,
        "target_scope": "two_ordinary_system_b_files_only", "files": measured,
        "source_recipes": dict((APEX_RECIPE, XML_RECIPE)),
        "source_inputs": {v.PORTABLE.relative_to(PROJECT).as_posix(): v.DIGEST,
                          c.QUEST[0]: c.QUEST[2], c.VRX[0]: c.VRX[2]},
        "original_vendor_composer_declaration_sha256": vrx_meta["sha256"],
        "non_graphics_xml_unchanged": True, "readback_used_as_build_input": False,
        "partition_image": False, "deployable": False,
    })


def verify(run: Path) -> bool:
    '''Read the two allowlisted files from the approved B base only, never construct from it.'''
    tar_path = run / ARCHIVE
    measured = inspect_archive(tar_path)
    archive_hash = file_sha(tar_path)
    manifest_path = regular(run / MANIFEST)
    require(manifest_path.stat().st_size <= 16000, "Manifest length not allowed")
    report = json.loads(manifest_path.read_text(encoding="utf-8"))
    require(report.get("status") == "system_b_ordinary_overlay_built" and
            report.get("archive_sha256") == archive_hash and report.get("files") == measured,
            "Manifest does not describe the actual archive")
    c = source_component(XML_RECIPE, "overlay_compare_composer")
    h = c.loader(c.EXT4_HELPER, c.EXT4_HELPER_SHA, "overlay_compare_ext4")
    ext4 = h.load_ext4()
    sys.path.insert(0, str(PROJECT / "tests/package_validation"))
    r = c.loader(c.REFERENCE_HELPER, c.REFERENCE_HELPER_SHA, "overlay_compare_reference")
    manual = r._regular_path(PROJECT, r.READBACK)
    anchor = r._fingerprint(regular(manual).lstat())
    require(anchor[2] == r.EXPECTED_FILE_BYTES, "Unexpected approved readback length")
    evidence = r._read_json(r.DEFAULT_RECEIPT)["live"]
    require(evidence["evidence_type"] == r.LIVE_TYPE and evidence["active_slot"] == "_b",
            "Independent B receipt missing")
    sizes = r._slots(evidence["partition_size_bytes"], "_b")
    entries = {}
    with manual.open("rb", buffering=0) as f:
        require(r._fingerprint(os.fstat(f.fileno())) == anchor, "Reference changed before open")
        tables = r.inspect_stock_metadata(f, anchor[2])
        extents, _ = r._choose(tables, h.B_TABLE_SHA, sizes)
        volume = ext4.Volume(h.ExtentView(f, extents["system_b"], sizes["system_b"]))
        for path in PATHS:
            try:
                inode = volume.inode_at("/" + path)
                target = h.file_metadata(inode, measured[path]["bytes"])
                with inode.open() as stream:
                    target["sha256"] = sha(stream)
                entries[path] = {"target": target, "matches_archive": target == measured[path]}
            except (FileNotFoundError, ValueError) as exc:
                entries[path] = {"matches_archive": False, "error": str(exc)}
        require(r._fingerprint(os.fstat(f.fileno())) == anchor, "Reference changed during verification")
    require(r._fingerprint(manual.lstat()) == anchor, "Reference changed after verification")
    require(file_sha(tar_path) == archive_hash, "Candidate changed during verification")
    equal = all(x["matches_archive"] for x in entries.values())
    write_new(run / "compare-b-base.json", {
        "status": "allowlisted_system_b_overlay_matches" if equal else "allowlisted_system_b_overlay_mismatch",
        "files": entries, "archive_sha256": archive_hash,
        "target_kind": "manual_readback_system_b_base_not_merged_runtime",
        "matches_entire_partition": False, "readback_used_as_build_input": False, "deployable": False,
    })
    return equal


def main() -> int:
    '''Keep staged artifact generation separate from manual readback verification.'''
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build", "verify"))
    parser.add_argument("--run-name", required=True)
    args = parser.parse_args()
    try:
        run = run_path(args.run_name, new=args.mode == "build")
        if args.mode == "build":
            build(run)
            return 0
        return 0 if verify(run) else 1
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(json.dumps({"status": "system_b_ordinary_overlay_blocked", "reason": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
