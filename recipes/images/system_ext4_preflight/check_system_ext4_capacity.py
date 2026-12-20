'''Read-only hardware-independent preflight for a future SYSTEM ext4 assembly.'''
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import struct
import sys

PROJECT = Path(__file__).resolve().parents[3]
DONOR = "inputs/quest_pro_v74/partitions/quest_system.img"
DONOR_BYTES = 1178271744
DONOR_SHA = "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf"
TOOLROOT = "toolchain/local/ext4"
# Explicit tool identity pins from manifests/local-inputs.lock.json; not capability attestations.
WINDOWS_PINS = [["debugfs.exe",181779,"cb2228400b88b60e685d7ca8815b7f3d7773aeb53f2943586545b66568dd745a"],["e2fsck.exe",274963,"aadfcfbb1f69e2e4af9980c566f718d34177acb4529a6ae29af4f2f01984f378"],["mke2fs.exe",112147,"331db8437a30d2fde2c0e49572ab413832dc907e2a902f21720be81cdae68d42"],["resize2fs.exe",50195,"1f4a0b059e8fab833dc618f5f32418c65c5f374bd6d3b1b71d2241555c2d6cab"],["cygblkid-1.dll",292883,"876bff927ac5f50be592153599f2a24b3eac7d857ae208294580325aadcdf6a1"],["cygcom_err-2.dll",12819,"00ae02a58608150cd8769e63516107e48536405b39034c906740bdc2594fced5"],["cyge2p-2.dll",29715,"78ac95572cfc877698bb0b5387b01923bf6e5681b3c6bd8335bec1e54a595389"],["cygext2fs-2.dll",281619,"b958e08a0c03bb5c48905f2360e97bac82379ea038efc946490bc9d91bb34778"],["cyggcc_s-seh-1.dll",98323,"457fe25a2e7c489654d8f4b5ab384485a3f4acc86d9d00c3835dbae9072317a8"],["cygiconv-2.dll",1104915,"ef60ac449ec718c1724bad21c9e0c9904659ada9644f3ac7ea8ad5d5b8d8140e"],["cygintl-8.dll",201747,"898d8279da22f88fad04ee2ed9a82572a6bc6b425893849bcb8ecac76148fe48"],["cygss-2.dll",22547,"ebffb56beb6059cb3970c288e157ada1168079e6825bf438c16a451f67051720"],["cyguuid-1.dll",28179,"9abd4a72f3144c9aa9d7b61bf4d57794859434067d93ac998eecf911bcfe6b47"],["cygwin1.dll",3246645,"ed9d5379061e5de79c3375cc62246c2142ea1c97d94f4d16bfbea6fb1b7fc889"]]
CHUNK = 1 << 20
EXT4_MAGIC_OFFSET = 0x38
EXT4_RO_COMPAT_OFFSET = 0x64
SUPERBLOCK_OFFSET = 1024
SUPERBLOCK_BYTES = 1024
SHARED_BLOCKS = 0x4000  # e2fsprogs ext2_fs.h RO_COMPAT.
STAGING_SPACE_FLOOR = 2 * DONOR_BYTES + 114790400


def require(ok: bool, why: str) -> None:
    '''Fail closed rather than assuming the environment is ready.'''
    if not ok:
        raise ValueError(why)


def ordinary(path: Path) -> Path:
    '''Accept only regular files reached without links or reparse points.'''
    for p in (path, *path.parents):
        st = p.lstat()
        require(not p.is_symlink() and not getattr(st, "st_file_attributes", 0) & 0x400,
                f"Linked input refused: {path.name}")
    require(stat.S_ISREG(path.lstat().st_mode), f"Not a regular file: {path.name}")
    return path


def digest(stream) -> str:
    '''Read an opaque byte stream for SHA-256, without interpreting file data.'''
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(CHUNK), b""):
        h.update(block)
    return h.hexdigest()


def state(st) -> tuple[int, ...]:
    '''Capture stable identity fields without the mutable access time.'''
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def pin(path: Path, bytes_expected: int, expected: str, include_header: bool = False):
    '''Verify single-file identity and optionally retrieve only the fixed ext4 header.'''
    with ordinary(path).open("rb") as f:
        s = os.fstat(f.fileno())
        require(s.st_size == bytes_expected and digest(f) == expected, f"Digest or size changed: {path.name}")
        header = None
        if include_header:
            f.seek(SUPERBLOCK_OFFSET)
            header = f.read(SUPERBLOCK_BYTES)
        require(state(os.fstat(f.fileno())) == state(s), f"Input changed during hashing: {path.name}")
        return header


def donor_features(header: bytes) -> dict:
    '''Decode magic and the single RO-compat word; do not parse any inodes or xattrs.'''
    require(len(header) == SUPERBLOCK_BYTES, "Short ext4 superblock header")
    require(struct.unpack_from("<H", header, EXT4_MAGIC_OFFSET)[0] == 0xEF53, "Expected raw ext4 superblock")
    ro = struct.unpack_from("<I", header, EXT4_RO_COMPAT_OFFSET)[0]
    shared = bool(ro & SHARED_BLOCKS)
    return {"ro_compat": f"0x{ro:08x}", "shared_blocks": shared,
            "source_layout_status": "shared_blocks_present_read_only_source" if shared else "shared_blocks_not_declared",
            "direct_mutation_approved": False}


def tool_candidates() -> dict:
    '''Look up named tools; do not run WSL, system binaries, or repo tools.'''
    found = {"e2fsdroid": bool(shutil.which("e2fsdroid")),
             "wsl_launcher": bool(shutil.which("wsl.exe")) if os.name == "nt" else False}
    for path in (PROJECT / TOOLROOT / ("e2fsdroid.exe" if os.name == "nt" else "e2fsdroid"),
                 PROJECT / "toolchain/local/android-ext4" / ("e2fsdroid.exe" if os.name == "nt" else "e2fsdroid")):
        if path.is_file():
            found["e2fsdroid"] = True
    return {"observed_candidates": found,
            "android_builder_identity": "installed_unpinned" if found["e2fsdroid"] else "not_installed",
            "names_only_not_a_runnable_or_preservation_proof": True}


def tool_identities() -> dict:
    '''Hash only the explicit known ext4 tool set; no dynamic DLL resolution or execution.'''
    results = {}
    for name, length, expected in WINDOWS_PINS:
        path = PROJECT / TOOLROOT / name
        try:
            pin(path, length, expected)
            results[name] = "pinned_identity_match"
        except FileNotFoundError:
            results[name] = "not_installed"
        except (OSError, ValueError):
            results[name] = "pin_mismatch_or_unreadable"
    return {"kind": "known_windows_cygwin_package", "per_file": results,
            "pinned_count": sum(s == "pinned_identity_match" for s in results.values()),
            "configured_count": len(results), "currently_executable_proven": False}


def preflight() -> dict:
    '''Make a read-only status report; it never grants an assembly capability.'''
    status = {}
    try:
        header = pin(PROJECT / DONOR, DONOR_BYTES, DONOR_SHA, include_header=True)
        status = {"status": "pinned_original_verified", "path": DONOR,
                  **donor_features(header)}
    except FileNotFoundError:
        status = {"status": "original_not_present", "path": DONOR}
    except (OSError, ValueError) as exc:
        status = {"status": "original_invalid_or_unreadable", "path": DONOR, "reason": str(exc)}
    free = shutil.disk_usage(PROJECT).free
    return {
        "schema": 1, "status": "capability_verification_required", "host": {
            "platform": platform.system(), "machine": platform.machine(),
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "project_volume_free_bytes": free, "rough_workspace_floor_bytes": STAGING_SPACE_FLOOR,
            "rough_volume_space_available": free >= STAGING_SPACE_FLOOR,
            "write_access_tested": False, "execution_tested": False,
        },
        "donor": status, "known_tools": tool_identities(), "potential_tools": tool_candidates(),
        "metadata_preservation": "capability_verification_required",
        "required_separate_evidence": ["exact_builder_and_dependency_pins_for_host",
                                       "independent_metadata_preservation_attestation",
                                       "approved_new_output_only_assembly_method",
                                       "documented_shared_blocks_handling_without_source_mutation"],
        "target_or_xattr_payloads_read": False, "tool_executed": False, "image_written": False,
        "assembly_allowed": False, "deployable": False,
    }


def self_test() -> int:
    '''Exercise the classifier on fabricated headers only; never create a filesystem.'''
    x = bytearray(SUPERBLOCK_BYTES)
    struct.pack_into("<H", x, EXT4_MAGIC_OFFSET, 0xEF53)
    assert donor_features(x)["source_layout_status"] == "shared_blocks_not_declared"
    struct.pack_into("<I", x, EXT4_RO_COMPAT_OFFSET, SHARED_BLOCKS | 0x0400)
    assert donor_features(x)["source_layout_status"] == "shared_blocks_present_read_only_source"
    assert donor_features(x)["direct_mutation_approved"] is False
    for bad in (b"", bytes(SUPERBLOCK_BYTES)):
        try:
            donor_features(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid header was accepted")
    print("5 read-only preflight classifier checks passed; no filesystem or metadata test.")
    return 0


def main() -> int:
    '''Standard output only. Exit 1 is the intentional capability hold.'''
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    try:
        report = preflight()
    except OSError as exc:
        print(json.dumps({"status": "preflight_unavailable", "reason": str(exc),
                          "assembly_allowed": False}))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["donor"]["status"] in ("pinned_original_verified", "original_not_present") else 2


if __name__ == "__main__":
    raise SystemExit(main())
