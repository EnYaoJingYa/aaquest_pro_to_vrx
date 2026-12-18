'''Stage one unchanged VNDK compatibility APEX; independently verify manual SYSTEM_B.'''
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
import tarfile

PROJECT = Path(__file__).resolve().parents[3]
PORTABLE = PROJECT / "inputs/blobs/android_12l_gsi/gsi_vndk_v30.apex"
HISTORICAL = PROJECT.parent / "inputs/gsi_vndk_v30.apex"
STOCK = PROJECT / "inputs/blobs/quest_pro_v74/quest_system.img"
RUN_ROOT = PROJECT / "out/system_vndk"
SIZE = 114_774_647
DIGEST = "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a"
STOCK_SIZE = 1_178_271_744
STOCK_DIGEST = "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf"
NAME = "system/apex/com.android.vndk.v30.apex"
ARCHIVE = "system-b-vndk-v30-staging-only.tar"
CHUNK = 1 << 20


def require(test: bool, reason: str) -> None:
    '''Fail closed on missing, changed or unexpected inputs.'''
    if not test:
        raise ValueError(reason)


def check_path(path: Path) -> Path:
    '''Reject reparse points on a bounded path and all existing parents.'''
    for p in (path, *path.parents):
        try:
            attrs = p.lstat()
        except FileNotFoundError:
            continue
        require(not p.is_symlink() and not getattr(attrs, "st_file_attributes", 0) & 0x400,
                f"Reparse point rejected: {p.name}")
    return path


def regular(path: Path) -> Path:
    '''Require a regular file on the requested path.'''
    require(stat.S_ISREG(check_path(path).lstat().st_mode), f"Expected file: {path.name}")
    return path


def sha(stream) -> str:
    '''Hash one scoped file in bounded blocks.'''
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(CHUNK), b""):
        digest.update(block)
    return digest.hexdigest()


def file_sha(path: Path) -> str:
    '''Hash a bounded regular file.'''
    with regular(path).open("rb") as stream:
        return sha(stream)


def run_path(label: str, fresh: bool) -> Path:
    '''Select a fresh build or existing comparison folder under out only.'''
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", label) is not None, "Invalid run identifier")
    path = check_path(RUN_ROOT / label)
    require(path.resolve().is_relative_to(PROJECT / "out"), "Output path escaped out")
    require((not path.exists()) if fresh else path.is_dir(), "Unexpected build/verify output folder state")
    return path


def source_path() -> tuple[Path, str]:
    '''Prefer a portable pinned dependency; otherwise use the fixed existing project asset.'''
    for path, provenance in ((PORTABLE, "portable_locked_gsi_apex"), (HISTORICAL, "verified_historical_gsi_apex")):
        check_path(path)
        if path.exists():
            return regular(path), provenance
    raise ValueError("Pinned existing Android 12L GSI APEX not found")


def file_record() -> dict:
    '''Expected metadata for the sole packaged compatibility dependency.'''
    return {"bytes": SIZE, "mode": 0o644, "uid": 0, "gid": 0, "sha256": DIGEST}


def inspect_archive(artifact: Path) -> dict:
    '''Independently reopen and confirm the only archive member without extraction.'''
    with tarfile.open(regular(artifact), "r:") as package:
        entries = package.getmembers()
        require(len(entries) == 1, "Expected one file only")
        x = entries[0]
        require(x.isfile() and x.name == NAME and not x.pax_headers, "Invalid archive entry")
        require((x.size, x.mode, x.uid, x.gid, x.mtime) == (SIZE, 0o644, 0, 0, 0),
                "Unexpected archive entry metadata")
        data = package.extractfile(x)
        require(data is not None, "Archive content missing")
        with data:
            require(sha(data) == DIGEST, "Archive content digest mismatch")
        return file_record()


def save(path: Path, data: dict) -> None:
    '''Write a new immutable status receipt and show the same result on stdout.'''
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print(json.dumps(data, sort_keys=True), flush=True)


def generation(st) -> tuple[int, ...]:
    """Ignore atime, which legitimately changes when Windows reads the source."""
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def build(run: Path) -> None:
    '''Stage from hashed original inputs only; never open target/readback paths.'''
    original, provenance = source_path()
    require(regular(STOCK).stat().st_size == STOCK_SIZE and file_sha(STOCK) == STOCK_DIGEST,
            "Not the locked Quest Pro v74 SYSTEM baseline")
    artifact = run / ARCHIVE
    with original.open("rb") as data:
        anchor = os.fstat(data.fileno())
        require(anchor.st_size == SIZE and sha(data) == DIGEST, "GSI APEX digest mismatch")
        data.seek(0)
        run.mkdir(parents=True, exist_ok=False)
        member = tarfile.TarInfo(NAME)
        member.size, member.mode = SIZE, 0o644
        member.uid = member.gid = member.mtime = 0
        with tarfile.open(artifact, "x", format=tarfile.USTAR_FORMAT) as package:
            package.addfile(member, data)
        require(generation(os.fstat(data.fileno())) == generation(anchor), "Source changed while staging")
    save(run / "build.json", {
        "status": "system_b_stock_vndk_staged", "archive": ARCHIVE, "archive_sha256": file_sha(artifact),
        "archive_bytes": artifact.stat().st_size, "entry": NAME, "file": inspect_archive(artifact),
        "source": provenance, "source_path": os.path.relpath(original, PROJECT).replace("\\", "/"),
        "stock_system_sha256": STOCK_DIGEST, "stock_system_role": "pinned_layout_baseline_only",
        "readback_used_as_build_input": False, "partition_image": False, "deployable": False,
    })


def verify(run: Path) -> bool:
    '''Compare the staged file to the existing approved read-only B base; build is not called.'''
    artifact = run / ARCHIVE
    staged = inspect_archive(artifact)
    helper = regular(PROJECT / "src/system_recovery/build_stock_ui_subset.py")
    spec = importlib.util.spec_from_file_location("scope_helpers", helper)
    require(spec is not None and spec.loader is not None, "Offline read-only helpers unavailable")
    ui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ui)
    ext4 = ui.load_ext4()
    sys.path.insert(0, str(PROJECT / "tests/v365"))
    import measure_readback_b_base as reference
    manual = reference._regular_path(PROJECT.parents[2], reference.READBACK)
    anchor = reference._fingerprint(regular(manual).lstat())
    require(anchor[2] == reference.EXPECTED_FILE_BYTES, "Unexpected approved readback length")
    evidence = reference._read_json(reference.DEFAULT_RECEIPT)["live"]
    require(evidence["evidence_type"] == reference.LIVE_TYPE and evidence["active_slot"] == "_b",
            "Independent B receipt missing")
    sizes = reference._slots(evidence["partition_size_bytes"], "_b")
    compare = None
    with manual.open("rb", buffering=0) as stream:
        require(reference._fingerprint(os.fstat(stream.fileno())) == anchor, "Reference changed before open")
        metadata = reference.inspect_stock_metadata(stream, anchor[2])
        extents, _ = reference._choose(metadata, ui.B_TABLE_SHA, sizes)
        v = ext4.Volume(ui.ExtentView(stream, extents["system_b"], sizes["system_b"]))
        try:
            inode = v.inode_at("/" + NAME)
            compare = ui.file_metadata(inode, SIZE)
            with inode.open() as f:
                compare["sha256"] = sha(f)
        except (FileNotFoundError, ValueError):
            compare = None
        require(reference._fingerprint(os.fstat(stream.fileno())) == anchor, "Reference changed during verification")
    require(reference._fingerprint(manual.lstat()) == anchor, "Reference changed after verification")
    same = compare == staged
    save(run / "compare-b-base.json", {
        "status": "allowlisted_system_b_vndk_matches" if same else "allowlisted_system_b_vndk_mismatch",
        "target_kind": "manual_readback_system_b_base_not_merged_runtime", "entry": NAME,
        "target": compare, "archive_sha256": file_sha(artifact), "matches_entire_partition": False,
        "readback_used_as_build_input": False, "deployable": False,
    })
    return same


def main() -> int:
    '''Run either the isolated build or the read-only verification.'''
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build", "verify"))
    parser.add_argument("--run-name", required=True)
    args = parser.parse_args()
    try:
        run = run_path(args.run_name, fresh=args.mode == "build")
        if args.mode == "build":
            build(run)
            return 0
        return 0 if verify(run) else 1
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(json.dumps({"status": "system_b_vndk_blocked", "reason": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
