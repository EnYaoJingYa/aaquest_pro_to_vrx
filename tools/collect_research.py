"""Copy explicitly selected historical analysis into a segregated local library.

Only import needs the old workspace. --verify uses the project copy and its
checksums only. No device access, decompilation, execution of artifacts or builds.
"""
from __future__ import annotations

import argparse
from collections import Counter, deque
import csv
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
from typing import Iterator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from reference_files import DEVICES, LOCAL, component, digest, directory, materialize, native, ordinary, require

WORKSPACE = ROOT.parent
SELECTIONS = ("rom", "workspace")
ORIGINS = (*DEVICES, "comparison", "unconfirmed")
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".gradle", "node_modules", "ovrport", ".venv"}
SKIP_SUFFIXES = {".pyc", ".o", ".obj", ".pk8", ".jks", ".pfx", ".key", ".pem", ".p12", ".keystore",
                 ".part", ".partial", ".lock~", ".tmp", ".bak", ".log"}
SKIP_FILES = {"desktop.ini", "thumbs.db", "local.properties", "keystore.properties", "credentials.json",
              "device_calibration.xml", "xr_device_config.json", "payload.bin"}


def relative(s: str) -> Path:
    """Accept literal, portable, workspace-relative paths, never wildcard patterns."""
    p = PurePosixPath(s)
    require(bool(p.parts) and not p.is_absolute() and p.as_posix() == s and ".." not in p.parts
            and not any(c in s for c in '\\:*?"<>|\0') and all(k == k.rstrip(". ") for k in p.parts)
            and not any(k.casefold() in SKIP_DIRS for k in p.parts), f"Unsafe selection {s!r}")
    return Path(*p.parts)


def allowed(name: str) -> bool:
    lower = name.casefold()
    return (lower not in SKIP_FILES and Path(lower).suffix not in SKIP_SUFFIXES
            and (not lower.endswith(".img") or lower == "apex_payload.img"))


def groups(label: str) -> tuple[list[dict], str]:
    path = ROOT / "manifests" / f"research-{label}.json"
    data = path.read_bytes()
    items = json.loads(data)["groups"]
    used = set()
    for group in items:
        p = relative(group["path"])
        require(group["origin"] in ORIGINS and bool(group["note"].strip()), "Missing provenance")
        require(p not in used and not (WORKSPACE / p).is_relative_to(ROOT)
                and not ROOT.is_relative_to(WORKSPACE / p), f"Duplicate or recursive selection {p}")
        for name in group.get("exclude", []):
            relative(name)
        used.add(p)
    return items, hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=1)
def archived_sources(workspace: Path) -> dict[Path, Path]:
    """Translate a reviewed prefix only during explicit import from the former workspace."""
    index = workspace / "_archive" / "relocation.csv"
    if not index.exists():
        return {}
    ordinary(index.parent, directory=True)
    ordinary(index)
    require(digest(index) == "cacd8315d50c8e0ac5aaef338468dc6cba057669c9f03c4c3956e7243a7e5b43",
            "Unrecognized historical relocation index")
    with index.open(encoding="utf-8-sig", newline="") as src:
        return {Path(r["from"]): Path(r["to"]) for r in csv.DictReader(src)}


@lru_cache(maxsize=2048)
def import_base(workspace: Path, sub: Path) -> Path:
    if (workspace / sub).exists():
        return workspace / sub
    mapping = archived_sources(workspace)
    for prefix in (sub, *sub.parents):
        if prefix in mapping:
            dest = mapping[prefix]
            require(dest.parts[0] == "_archive" and ".." not in dest.parts, "Outside archive")
            return workspace / dest / sub.relative_to(prefix)
    return workspace / sub


def walk(group: dict, skipped: Counter) -> Iterator[tuple[Path, Path]]:
    """Do not follow any junction, offline file, symlink or linked ancestor."""
    sub = relative(group["path"])
    base = import_base(WORKSPACE, sub)
    for parent in list(reversed(base.parents)):
        ordinary(parent, directory=True)
    exclusions = {relative(x) for x in group.get("exclude", [])}
    stack = [(base, sub)]
    while stack:
        path, local = stack.pop()
        if path.relative_to(base) in exclusions or path.name.casefold() in SKIP_DIRS:
            skipped["excluded"] += 1
            continue
        st = os.lstat(native(path))
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x441400:
            skipped["linked_or_offline"] += 1
            continue
        if stat.S_ISDIR(st.st_mode):
            with os.scandir(native(path)) as entries:
                names = sorted(e.name for e in entries)
            seen = set()
            for name in names:
                stack.append((path / name, local / component(name, seen)))
        elif stat.S_ISREG(st.st_mode) and allowed(path.name):
            yield path, local
        else:
            skipped["filtered"] += 1


def chunks(path: Path) -> Iterator[bytes]:
    with open(native(path), "rb") as stream:
        yield from iter(lambda: stream.read(2 << 20), b"")


def inventory(label: str) -> Path:
    return LOCAL / f"research-{label}.json"


def copy_one(i: int, origin: str, path: Path, local: Path, before: os.stat_result, source: Path) -> dict:
    sha = materialize(LOCAL / local, chunks(path), before.st_size, verify=False)
    after = ordinary(path)
    require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns), f"Source changed: {local}")
    return {"group": i, "origin": origin, "source": source.as_posix(),
            "local": local.as_posix(), "bytes": before.st_size, "sha256": sha}


def transfer(label: str, plan: bool = False, workers: int = 1) -> dict:
    require(1 <= workers <= 8, "Choose between 1 and 8 workers")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return copy_selection(label, plan, pool)


def copy_selection(label: str, plan: bool, pool: ThreadPoolExecutor) -> dict:
    items, pin = groups(label)
    pending = deque()
    seen = set()
    checked_dirs = set()
    totals = Counter()
    skipped = Counter()
    rows = []
    for i, group in enumerate(items):
        origin = group["origin"]
        sub = relative(group["path"])
        base = import_base(WORKSPACE, sub)
        for path, rel in walk(group, skipped):
            before = ordinary(path)
            local = Path(origin) / "reverse" / rel
            target = LOCAL / local
            require(path not in seen, f"Overlapping selection: {rel}")
            seen.add(path)
            totals[origin] += before.st_size
            if plan:
                continue
            if target.parent not in checked_dirs:
                directory(target.parent, create=True)
                checked_dirs.add(target.parent)
            pending.append(pool.submit(copy_one, i, origin, path, local, before, sub / path.relative_to(base)))
            if len(pending) >= 32:
                rows.append(pending.popleft().result())
                if len(rows) % 2000 == 0:
                    print(f"{label}: {len(rows)} local files verified", file=sys.stderr, flush=True)
    rows.extend(task.result() for task in pending)
    report = {"schema": 1, "selection": label, "selection_sha256": pin, "files": len(seen),
              "bytes": sum(totals.values()), "bytes_by_group": dict(totals), "skipped": dict(skipped)}
    if not plan:
        require(bool(rows), "Empty research set")
        data = (json.dumps(report | {"entries": sorted(rows, key=lambda row: row["local"])},
                           ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
        report["index_sha256"] = materialize(inventory(label), [data], len(data), verify=False)
    return report


def verify_local(label: str) -> dict:
    items, pin = groups(label)
    directory(LOCAL, create=False)
    index = inventory(label)
    ordinary(index)
    report = json.loads(index.read_text("utf-8"))
    rows = report.pop("entries")
    require(report["selection_sha256"] == pin and report["selection"] == label and report["files"] == len(rows)
            and sum(x["bytes"] for x in rows) == report["bytes"], "Research index disagrees with selection")
    seen = set()
    checked_dirs = set()
    for record in rows:
        source = relative(record["source"])
        local = relative(record["local"])
        group = items[record["group"]]
        require(local.parts[:2] == (group["origin"], "reverse") and group["origin"] == record["origin"]
                and source.is_relative_to(relative(group["path"])) and local not in seen, "Incorrect provenance")
        seen.add(local)
        path = LOCAL / local
        if path.parent not in checked_dirs:
            directory(path.parent, create=False)
            checked_dirs.add(path.parent)
        info = ordinary(path)
        require(info.st_nlink == 1 and info.st_size == record["bytes"] and digest(path) == record["sha256"],
                f"Research file mismatch: {local}")
    report["index_sha256"] = digest(index)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", choices=SELECTIONS, nargs="+", default=SELECTIONS)
    parser.add_argument("--workers", type=int, default=1, help="Bounded local file copies, from 1 to 8")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    for label in args.selection:
        result = verify_local(label) if args.verify else transfer(label, args.plan, args.workers)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
