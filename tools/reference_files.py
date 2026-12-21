"""Shared local-only file checks for the firmware and research library."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "reference/local"
DEVICES = ("quest_pro_v74", "vrx_1154", "quest3_v74", "quest2_v74")
RESTRICTED = 0x441400  # Reparse points, offline files, recall-on-access/open.
RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)", re.I)


def require(value: object, reason: str) -> None:
    if not value:
        raise ValueError(reason)


def native(path: Path) -> str:
    """Use extended paths for the deeply nested factory trees on Windows."""
    name = str(path)
    if os.name == "nt" and len(name) >= 245 and path.is_absolute():
        return "\\\\?\\" + name
    return name


def ordinary(path: Path, *, directory: bool = False) -> os.stat_result:
    s = os.lstat(native(path))
    check = stat.S_ISDIR if directory else stat.S_ISREG
    require(check(s.st_mode) and not getattr(s, "st_file_attributes", 0) & RESTRICTED,
            f"Not an ordinary local {'folder' if directory else 'file'}: {path}")
    return s


def directory(path: Path, *, create: bool) -> None:
    """Check the directory chain before creating any missing child."""
    rel = path.relative_to(ROOT)
    require(".." not in rel.parts, "Invalid destination")
    parent = ROOT
    for part in rel.parts:
        parent = parent / part
        if create and not os.path.lexists(native(parent)):
            try:
                os.mkdir(native(parent))
            except FileExistsError:
                pass
        ordinary(parent, directory=True)


def component(name: str, seen: set[str]) -> str:
    """Escape non-portable names deterministically and retain the original name in inventory."""
    require(name not in ("", ".", "..") and "/" not in name and "\0" not in name, "Unsafe component")
    result = name
    if (name.casefold() in seen or name.startswith("~vrx-") or name.endswith((" ", "."))
            or RESERVED.match(name) or re.search(r'[\\:*?"<>|\x00-\x1f]', name)
            or len(name.encode("utf-16-le")) > 460):
        result = "~vrx-" + hashlib.sha256(name.encode("utf-8")).hexdigest()
    require(result.casefold() not in seen, "Name collision")
    seen.add(result.casefold())
    return result


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(native(path), "rb") as src:
        for chunk in iter(lambda: src.read(2 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def materialize(path: Path, blocks: Iterable[bytes], length: int, *, verify: bool) -> str:
    """Never replace existing data. Read every file back and compare its full digest."""
    exists = os.path.lexists(native(path))
    require(not verify or exists, f"Missing: {path}")
    if exists:
        require(ordinary(path).st_size == length, f"Size mismatch: {path}")
    h = hashlib.sha256()
    n = 0
    stream = None
    try:
        if not exists:
            stream = open(native(path), "xb")
        for chunk in blocks:
            n += len(chunk)
            require(n <= length, "Source larger than expected")
            h.update(chunk)
            if stream is not None:
                stream.write(chunk)
        require(n == length, f"Short source: {path}")
        if stream is not None:
            stream.close()
        info = ordinary(path)
        require(info.st_size == n and info.st_nlink == 1 and digest(path) == h.hexdigest(),
                f"Destination changed or content mismatch: {path}")
    except BaseException:
        if stream is not None:
            stream.close()
            # Remove only a partial file that this call exclusively created.
            os.unlink(native(path))
        raise
    return h.hexdigest()
