"""Collect only a freshly created, isolated synthetic fixture into tree evidence."""

from __future__ import annotations

import ctypes
import hashlib
import os
import stat
import tempfile
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare_system_ext_inventory import _Invalid, _origin, _path

MAX_ITEMS = 64
MAX_FILE = 1 << 20
MAX_HASHED_BYTES = 4 << 20
REPARSE_POINT = 0x400
WINDOWS_EPOCH = 116_444_736_000_000_000


class CollectionError(ValueError):
    """A bounded synthetic input cannot be safely or completely collected."""


def _check(condition: bool, reason: str) -> None:
    if not condition:
        raise CollectionError(reason)


def _stamp(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_nlink, info.st_uid,
            info.st_gid, info.st_mtime_ns, info.st_ctime_ns)


def _ordinary_kind(info: os.stat_result) -> str:
    _check(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & REPARSE_POINT,
           "unsupported_link_or_reparse")
    if stat.S_ISDIR(info.st_mode):
        return "directory"
    if stat.S_ISREG(info.st_mode):
        return "file"
    raise CollectionError("unsupported_nonordinary_member")


def _fixture_times(path: Path, info: os.stat_result) -> dict[str, int]:
    if os.name != "nt":
        created = getattr(info, "st_birthtime_ns", None)
        _check(type(created) is int, "birthtime_unavailable")
        return {"mtime": info.st_mtime_ns, "ctime": info.st_ctime_ns, "birthtime": created}

    # Python 3.10 on Windows reports creation as st_ctime. Query native
    # creation and change times separately rather than counting one field twice.
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_int64) for name in ("creation", "access", "write", "change")] + [
            ("attributes", wintypes.DWORD),
        ]

    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = dll.CreateFileW
    open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_file.restype = wintypes.HANDLE
    get_info = dll.GetFileInformationByHandleEx
    get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    close = dll.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = open_file(str(path), 0x80, 7, None, 3, 0x02200000, None)
    _check(handle not in (None, ctypes.c_void_p(-1).value), "native_fixture_timestamp_open_failed")
    out = FileBasicInfo()
    try:
        _check(bool(get_info(handle, 0, ctypes.byref(out), ctypes.sizeof(out))), "native_fixture_timestamp_unavailable")
    finally:
        close(handle)
    _check(not out.attributes & REPARSE_POINT, "unsupported_link_or_reparse")
    _check(all(t >= WINDOWS_EPOCH for t in (out.creation, out.write, out.change)), "timestamp_outside_fixture_scope")
    return {"mtime": (out.write - WINDOWS_EPOCH) * 100, "ctime": (out.change - WINDOWS_EPOCH) * 100,
            "birthtime": (out.creation - WINDOWS_EPOCH) * 100}


def _metadata(path: Path, info: os.stat_result) -> dict[str, Any]:
    mode = stat.S_IMODE(info.st_mode)
    _check(0 <= mode <= 0o777 and info.st_uid >= 0 and info.st_gid >= 0, "unsupported_fixture_metadata")
    return {"mode": f"{mode:04o}", "uid": info.st_uid, "gid": info.st_gid,
            "timestamps_ns": _fixture_times(path, info), "user_xattr_sha256": {}}


class SyntheticTree:
    """Mint a private-to-the-test temporary tree; never accept a caller-selected root."""

    def __init__(self) -> None:
        self._temp: tempfile.TemporaryDirectory[str] | None = None
        self._root: Path | None = None
        self._root_id: tuple[int, int] | None = None
        self._members: dict[str, tuple[str, int, int]] = {}

    def __enter__(self) -> SyntheticTree:
        _check(self._temp is None and not self._members, "fixture_already_initialized")
        self._temp = tempfile.TemporaryDirectory(prefix="vrx-synthetic-tree-")
        self._root = Path(self._temp.name).resolve(strict=True)
        info = self._root.lstat()
        _check(_ordinary_kind(info) == "directory" and info.st_ino > 0, "fixture_root_unavailable")
        self._root_id = info.st_dev, info.st_ino
        return self

    def __exit__(self, *exc: object) -> None:
        if self._temp is not None:
            self._temp.cleanup()
        self._temp = None
        self._root = None

    def _active_root(self) -> Path:
        _check(self._root is not None, "fixture_not_active")
        root = self._root
        assert root is not None
        now = root.lstat()
        _check(_ordinary_kind(now) == "directory" and self._root_id == (now.st_dev, now.st_ino),
               "fixture_root_changed")
        return root

    def _leaf_to_create(self, value: str) -> tuple[str, Path]:
        try:
            path = _path(value)
        except _Invalid as error:
            raise CollectionError("invalid_fixture_path") from error
        _check(len(self._members) < MAX_ITEMS and path.casefold() not in {p.casefold() for p in self._members},
               "invalid_fixture_member_count_or_alias")
        root = self._active_root()
        pieces = path.split("/")
        for i in range(1, len(pieces)):
            parent = "/".join(pieces[:i])
            saved = self._members.get(parent)
            _check(saved is not None, "fixture_parent_not_registered")
            info = root.joinpath(*pieces[:i]).lstat()
            _check(saved == ("directory", info.st_dev, info.st_ino) and _ordinary_kind(info) == "directory",
                   "fixture_parent_changed")
        return path, root.joinpath(*pieces)

    def _register(self, path: str, leaf: Path, kind: str) -> None:
        info = leaf.lstat()
        _check(_ordinary_kind(info) == kind and info.st_ino > 0, "unrecognized_fixture_identity")
        self._members[path] = kind, info.st_dev, info.st_ino

    def directory(self, value: str) -> None:
        """Create one registered synthetic directory."""
        path, leaf = self._leaf_to_create(value)
        leaf.mkdir()
        self._register(path, leaf, "directory")

    def file(self, value: str, data: bytes) -> None:
        """Create one exclusive synthetic file from bounded in-memory fixture bytes."""
        _check(type(data) is bytes and len(data) <= MAX_FILE, "fixture_file_input_exceeds_bound")
        path, leaf = self._leaf_to_create(value)
        with leaf.open("xb") as f:
            f.write(data)
        self._register(path, leaf, "file")

    def hardlink(self, value: str, existing: str) -> None:
        """Link only an existing file already minted by this fixture."""
        canonical = _path(existing)
        path, leaf = self._leaf_to_create(value)
        _check(canonical in self._members, "link_source_not_in_fixture")
        source = self._active_root().joinpath(*canonical.split("/"))
        info = source.lstat()
        _check(_ordinary_kind(info) == "file"
               and self._members[canonical] == ("file", info.st_dev, info.st_ino), "link_source_not_in_fixture")
        os.link(source, leaf, follow_symlinks=False)
        self._register(path, leaf, "file")

    def _scan(self, root: Path) -> dict[str, os.stat_result]:
        captured = {}
        pending = [("", root)]
        while pending:
            prefix, path = pending.pop()
            with os.scandir(path) as entries:
                for entry in entries:
                    key = f"{prefix}/{entry.name}" if prefix else entry.name
                    _check(len(captured) < MAX_ITEMS and key in self._members, "unregistered_or_omitted_fixture_path")
                    # DirEntry.stat on Windows does not populate the stable file ID and link count.
                    info = Path(entry.path).lstat()
                    kind = _ordinary_kind(info)
                    _check(self._members[key] == (kind, info.st_dev, info.st_ino), "fixture_member_changed")
                    captured[key] = info
                    if kind == "directory":
                        pending.append((key, Path(entry.path)))
        _check(set(captured) == set(self._members), "unregistered_or_omitted_fixture_path")
        link_counts = Counter((s.st_dev, s.st_ino) for s in captured.values() if stat.S_ISREG(s.st_mode))
        _check(all(s.st_nlink == link_counts[(s.st_dev, s.st_ino)] for s in captured.values()
                   if stat.S_ISREG(s.st_mode)), "hardlink_outside_fixture")
        return captured

    @staticmethod
    def _file_digest(path: Path, info: os.stat_result) -> str:
        _check(0 <= info.st_size <= MAX_FILE, "member_exceeds_file_bound")
        digest, left = hashlib.sha256(), info.st_size
        with path.open("rb", buffering=0) as f:
            _check(_stamp(os.fstat(f.fileno())) == _stamp(info), "fixture_changed_before_read")
            while left:
                chunk = f.read(min(left, 65536))
                _check(bool(chunk), "fixture_changed_during_read")
                left -= len(chunk)
                digest.update(chunk)
            _check(_stamp(os.fstat(f.fileno())) == _stamp(info), "fixture_changed_during_read")
        _check(_stamp(path.lstat()) == _stamp(info), "fixture_changed_after_read")
        return digest.hexdigest()

    def collect(self, role: str, origins: dict[str, dict[str, str]]) -> dict[str, Any]:
        """Return the comparator's synthetic schema, or reject incomplete fixture evidence.

        Provenance in origins is explicitly declared by the synthetic fixture, not
        inferred from content. The fixture API does not set, read, or prove xattrs.
        """
        try:
            root = self._active_root()
            _check(role in ("expected", "projected") and type(origins) is dict
                   and set(origins) == set(self._members), "missing_or_extra_fixture_origin")
            root_info = root.lstat()
            initial = self._scan(root)
            files = [s for s in initial.values() if stat.S_ISREG(s.st_mode)]
            _check(sum(s.st_size for s in files) <= MAX_HASHED_BYTES, "tree_exceeds_hash_budget")
            groups: dict[tuple[int, int], str] = {}
            rows = []
            for key, info in sorted(initial.items()):
                path = root.joinpath(*key.split("/"))
                _check(_stamp(path.lstat()) == _stamp(info), "fixture_member_changed")
                kind = _ordinary_kind(info)
                _origin(origins[key], kind)
                result = {"path": key, "kind": kind, "review": "ordinary_reviewed",
                          "metadata": _metadata(path, info), "origin": deepcopy(origins[key])}
                if kind == "file":
                    group = groups.setdefault((info.st_dev, info.st_ino), f"inode-{len(groups) + 1}")
                    result.update(bytes=info.st_size, sha256=self._file_digest(path, info),
                                  hardlink_group=group if info.st_nlink > 1 else None)
                rows.append(result)
            root_meta = _metadata(root, root_info)
            again = self._scan(root)
            _check(_stamp(root.lstat()) == _stamp(root_info)
                   and all(_stamp(again[k]) == _stamp(initial[k]) for k in initial), "fixture_tree_changed")
            return {"schema_version": 1, "scope": "synthetic_complete_ordinary_tree",
                    "role": role, "root_metadata": root_meta, "entries": rows}
        except (OSError, _Invalid):
            raise CollectionError("synthetic_fixture_io_or_schema_not_supported") from None
