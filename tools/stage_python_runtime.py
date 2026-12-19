"""Stage the Windows CPython/Unicorn runtime or verify it without the source install."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import os
from pathlib import Path
import stat
import sys


ROOT = Path(__file__).absolute().parents[1]
RUNTIME = ROOT / "toolchain/local/python310"
SITE = Path("Lib/site-packages")
DIST = SITE / "unicorn-2.1.3.dist-info"
ENGINE = SITE / "unicorn/lib/unicorn.dll"
PTH = b".\nDLLs\nLib\nLib\\site-packages\n"
RECEIPT = "runtime-files.json"
TABLE_SHA256 = "2663522f08a80ac9386550071493414e503c7f1bbcf59178edbf80e8d214e12c"
PINS = {
    "python.exe": "32ce1d2650ea8b9d394f5b8f94677d27888dccdc3713365bf903a8c465c9d776",
    "python310.dll": "058925e4bbfcb460a3c00ec824b8390583baef0c780a7c7ff01d43d9eec45f20",
    ENGINE.as_posix(): "292d4e25d1f552c692f0d70d27ee27ea86ffda463a1ec73332ea6938d52e72d0",
}
SKIP = {"__pycache__", "test", "tests", "site-packages", "idlelib", "tkinter",
        "turtledemo", "ensurepip", "venv", "lib2to3", "distutils"}


def check(path: Path) -> None:
    if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Rejected reparse point: {path}")


def walk(folder: Path, skip: set[str]) -> list[Path]:
    result = []
    for entry in folder.iterdir():
        if entry.name in skip:
            continue
        check(entry)
        if entry.is_dir():
            result.extend(walk(entry, skip))
        elif entry.is_file():
            result.append(entry)
    return result


def selection(home: Path) -> list[Path]:
    for directory in (Path("DLLs"), Path("Lib"), SITE, SITE / "unicorn", DIST):
        check(home / directory)
    paths = [Path(name) for name in ("python.exe", "python3.dll", "python310.dll",
             "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt")]
    for path in (home / "DLLs").iterdir():
        if path.suffix in {".pyd", ".dll"} and not path.name.startswith(
                ("_test", "_ctypes_test", "_tkinter", "tcl", "tk86")):
            paths.append(path.relative_to(home))
    paths.extend(p.relative_to(home) for p in walk(home / "Lib", SKIP)
                 if p.suffix == ".py" and p.name not in {"sitecustomize.py", "usercustomize.py"})
    paths.extend(p.relative_to(home) for p in walk(home / SITE / "unicorn", {"__pycache__", "include", "lib"})
                 if p.suffix == ".py" and p.name != "unicorn_py2.py")
    check(home / ENGINE.parent)
    paths.extend([ENGINE, DIST / "METADATA", DIST / "WHEEL"])
    for path in paths:
        check(home / path)
    return sorted(paths)


def describe(data: bytes) -> dict:
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def check_table(files: dict) -> None:
    for name, expected in PINS.items():
        if files[name]["sha256"] != expected:
            raise ValueError(f"Unexpected binary: {name}")
    fingerprint = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    if fingerprint != TABLE_SHA256:
        raise ValueError(f"Unexpected runtime file table: {fingerprint}")


def stage(home: Path) -> None:
    if sys.version_info[:3] != (3, 10, 6) or sys.maxsize != 2**63 - 1 or not sys.flags.no_site:
        raise ValueError("Stage with the original 64-bit Python 3.10.6 using -I -B -S")
    if home == RUNTIME:
        raise ValueError("Use --verify with the staged interpreter")
    check(home)
    paths = selection(home)
    record = home / DIST / "RECORD"
    check(record)
    with record.open(encoding="utf-8", newline="") as stream:
        wheel = {name: digest for name, digest, size in csv.reader(stream)}
    # Collect and validate bytes before creating the destination.
    payload = {p.as_posix(): (home / p).read_bytes() for p in paths}
    payload["python310._pth"] = PTH
    files = {name: describe(data) for name, data in payload.items()}
    check_table(files)
    for name, row in files.items():
        if name.startswith(SITE.as_posix() + "/"):
            key = Path(name).relative_to(SITE).as_posix()
            encoded = base64.urlsafe_b64encode(bytes.fromhex(row["sha256"])).decode().rstrip("=")
            if wheel.get(key) != "sha256=" + encoded:
                raise ValueError(f"Unicorn RECORD mismatch: {key}")
    receipt = {
        "source": str(home), "python": sys.version, "unicorn": "2.1.3",
        "unicorn_record_sha256": describe(record.read_bytes())["sha256"],
        "generated": ["python310._pth"], "files": files,
    }
    RUNTIME.mkdir(exist_ok=False)
    for name, data in payload.items():
        dest = RUNTIME / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)
    with (RUNTIME / RECEIPT).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(receipt, stream, indent=2, sort_keys=True)
        stream.write("\n")


def verify() -> None:
    check(RUNTIME)
    actual = {p.relative_to(RUNTIME).as_posix(): p for p in walk(RUNTIME, set())}
    files = json.loads(actual.pop(RECEIPT).read_bytes())["files"]
    check_table(files)
    if actual.keys() != files.keys():
        raise ValueError(f"Runtime file set changed: {actual.keys() ^ files.keys()}")
    for name, path in actual.items():
        if describe(path.read_bytes()) != files[name]:
            raise ValueError(f"Runtime content changed: {name}")
    print(f"Verified {len(files)} files, {sum(row['bytes'] for row in files.values())} bytes")
    print(f"File table SHA-256: {TABLE_SHA256}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Only check the local file receipt")
    args = parser.parse_args()
    if os.name != "nt" or not sys.flags.isolated or not sys.dont_write_bytecode:
        parser.error("Use Windows Python with -I -B")
    check(ROOT)
    for directory in (ROOT / "toolchain", RUNTIME.parent):
        if not args.verify:
            directory.mkdir(exist_ok=True)
        check(directory)
    if not args.verify:
        stage(Path(sys.executable).parent)
    verify()


if __name__ == "__main__":
    main()
