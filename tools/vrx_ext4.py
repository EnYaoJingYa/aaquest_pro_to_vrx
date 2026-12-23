"""Build unsigned development filesystems in an isolated, disposable workspace."""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import subprocess
from collections import Counter
from pathlib import Path

from ext4 import Volume
from vrx_sources import ROOT, factory

TOOLS = ROOT / "toolchain/local/ext4"


def verify_tools() -> None:
    """Verify native programs and their runtime libraries before executing them."""
    lock = json.loads((ROOT / "manifests/local-inputs.lock.json").read_bytes())
    files = {ROOT / row["path"]: row for row in lock["items"] if row["path"].startswith("toolchain/local/ext4/")}
    actual = {file for file in TOOLS.iterdir() if file.suffix.lower() in (".exe", ".dll")}
    if set(files) != actual or not actual:
        raise ValueError("Unexpected EXT tools or libraries")
    for path, pin in files.items():
        factory.verify_file(path, pin)


def attrs(inode, *, directory=False) -> tuple[int, int, int, bytes]:
    """Retain uid, gid, mode and SELinux label. Refuse to discard extra attributes."""
    labels = dict(inode.xattrs)
    if (set(labels) != {"security.selinux"} or inode.i_mode.value >> 12 != (4 if directory else 8)
            or (not directory and inode.i_links_count != 1)):
        raise ValueError("Unexpected inode type, link count or SELinux label set")
    linux = inode.osd2.linux2
    return (inode.i_uid | (linux.l_i_uid_high << 16), inode.i_gid | (linux.l_i_gid_high << 16),
            inode.i_mode.value, bytes(labels["security.selinux"]))


def symlink_attrs(inode) -> tuple[int, int, int, bytes]:
    """Retain ownership, mode and SELinux label of an existing symbolic link."""
    labels = dict(inode.xattrs)
    if (set(labels) != {"security.selinux"} or inode.i_mode.value >> 12 != 10
            or inode.i_links_count != 1):
        raise ValueError("Unexpected symlink type, link count or SELinux label set")
    linux = inode.osd2.linux2
    return (inode.i_uid | (linux.l_i_uid_high << 16), inode.i_gid | (linux.l_i_gid_high << 16),
            inode.i_mode.value, bytes(labels["security.selinux"]))


def tool(work: Path, name: str, *args: str) -> str:
    """Run only project tools against a private work directory."""
    proc = subprocess.run([TOOLS / (name + ".exe"), *args], cwd=work, capture_output=True,
                          env={**os.environ, "LC_ALL": "C", "TZ": "UTC"}, timeout=600)
    log = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    if proc.returncode or (name == "debugfs" and any(
        line and not line.startswith("debugfs ") for line in proc.stderr.decode(errors="replace").splitlines()
    )):
        raise ValueError(f"{name} exit {proc.returncode}: {log[-1800:]}")
    return log


def tree(volume: Volume):
    """Walk all directory entries without following symlinks or reading deleted inodes."""
    pending = [("/", volume.root)]
    seen = set()
    while pending:
        path, inode = pending.pop()
        yield path, inode
        if inode.i_mode.value >> 12 != 4:
            continue
        if inode.i_no in seen:
            raise ValueError("Directory cycle: " + path)
        seen.add(inode.i_no)
        for entry, _ in inode.opendir():
            if entry.name_bytes in (b".", b".."):
                continue
            child = path.rstrip("/") + "/" + entry.name_bytes.decode()
            pending.append((child, volume.inodes[entry.inode]))


def member_identity(inode) -> tuple:
    """Ignore build times and block locations while preserving Android-visible metadata."""
    linux = inode.osd2.linux2
    kind = inode.i_mode.value >> 12
    if kind == 8:
        digest = hashlib.sha256()
        with inode.open() as stream:
            while chunk := stream.read(1 << 20):
                digest.update(chunk)
        payload = digest.digest()
    elif kind == 10:
        payload = inode.readlink()
    elif kind == 4:
        payload = None
    else:
        raise ValueError(f"Unsupported inode kind {kind}")
    labels = tuple(sorted((key, bytes(value)) for key, value in inode.xattrs))
    return (kind, inode.i_mode.value, inode.i_uid, linux.l_i_uid_high, inode.i_gid, linux.l_i_gid_high,
            labels, payload, inode.i_links_count if kind != 4 else None)


class Filesystem:
    """Stage explicit file edits without flattening factory directory or shared block metadata."""

    def __init__(self, work: Path, source: Path, volume: Volume):
        self.work = work
        self.source = source
        self.volume = volume
        self.commands = []
        self.expected = {}
        self.deleted = set()
        self.symlinks = {}

    def original(self, path: str) -> bytes:
        """Read the input byte stream before applying an edit."""
        with self.volume.inode_at(path).open() as stream:
            return stream.read()

    def _check(self, path: str) -> None:
        if not re.fullmatch(r"/[A-Za-z0-9._/@+-]+", path) or ".." in path.split("/"):
            raise ValueError("Unexpected ext4 path")
        if path in self.expected or path in self.deleted:
            raise ValueError(f"Duplicate edit: {path}")

    def remove(self, path: str) -> None:
        """Remove only known single-link regular files."""
        self._check(path)
        if attrs(self.volume.inode_at(path))[2] >> 12 != 8:
            raise ValueError(f"Not a file: {path}")
        self.commands.append("rm " + path)
        self.deleted.add(path)

    def remove_empty(self, path: str) -> None:
        """Remove a directory in the staged image only after accounting for each child."""
        self._check(path)
        inode = self.volume.inode_at(path)
        attrs(inode, directory=True)
        children = {entry.name_bytes.decode() for entry, _ in inode.opendir()} - {".", ".."}
        if not children or any(path + "/" + child not in self.deleted for child in children):
            raise ValueError("Unaccounted directory contents: " + path)
        self.commands.append("rmdir " + path)
        self.deleted.add(path)

    def write(self, path: str, data: bytes, metadata: tuple | None = None) -> None:
        """Replace a file with its original metadata or create a new, explicitly labeled file."""
        self._check(path)
        if metadata is None:
            metadata = attrs(self.volume.inode_at(path))
            self.remove(path)
            self.deleted.remove(path)
        else:
            try:
                self.volume.inode_at(path)
            except FileNotFoundError:
                pass
            else:
                raise ValueError(f"Destination exists: {path}")
        stem = f"input{len(self.expected)}"
        (self.work / stem).write_bytes(data)
        # The bundled debugfs creates the directory entry relative to its current inode.
        directory, _, filename = path.rpartition("/")
        self.commands.extend([f"cd {directory or '/'}", f"write {stem} {filename}", "cd /"])
        self._metadata(path, metadata, hashlib.sha256(data).hexdigest())

    def replace(self, path: str, data: bytes, metadata: tuple) -> None:
        """Replace an existing regular file and install new metadata or a new SELinux label."""
        self._check(path)
        attrs(self.volume.inode_at(path))
        self.commands.append("rm " + path)
        stem = f"input{len(self.expected)}"
        (self.work / stem).write_bytes(data)
        directory, _, filename = path.rpartition("/")
        self.commands.extend([f"cd {directory or '/'}", f"write {stem} {filename}", "cd /"])
        self._metadata(path, metadata, hashlib.sha256(data).hexdigest())

    def mkdir(self, path: str, metadata: tuple) -> None:
        """Create a new, explicitly labelled directory without disturbing the original tree."""
        self._check(path)
        try:
            self.volume.inode_at(path)
        except FileNotFoundError:
            pass
        else:
            raise ValueError(f"Destination exists: {path}")
        directory, _, name = path.rpartition("/")
        self.commands.extend([f"cd {directory or '/'}", f"mkdir {name}", "cd /"])
        self._metadata(path, metadata, None)

    def symlink(self, path: str, target: str, metadata: tuple) -> None:
        """Create an absolute symbolic link with its original Android-visible metadata."""
        self._check(path)
        if not re.fullmatch(r"/[A-Za-z0-9._/@+-]+", target):
            raise ValueError("Unexpected symlink target")
        try:
            self.volume.inode_at(path)
        except FileNotFoundError:
            pass
        else:
            raise ValueError(f"Destination exists: {path}")
        self.commands.append(f"symlink {path} {target}")
        self.symlinks[path] = target
        self._metadata(path, metadata, None, kind=10)

    def _metadata(self, path: str, metadata: tuple, digest: str | None,
                  *, kind: int | None = None) -> None:
        uid, gid, mode, label = metadata
        expected_kind = kind if kind is not None else (4 if digest is None else 8)
        if mode >> 12 != expected_kind:
            raise ValueError(f"Unexpected inode type for {path}")
        stem = f"input{len(self.expected)}"
        (self.work / (stem + ".label")).write_bytes(label)
        self.commands.extend([f"set_inode_field {path} uid {uid}",
                              f"set_inode_field {path} gid {gid}", f"set_inode_field {path} mode 0{mode:o}",
                              f"ea_set -f {stem}.label {path} security.selinux"])
        self.expected[path] = (metadata, digest)

    def _guard_shared_blocks(self) -> tuple[list[str], Counter, set[int]]:
        """Keep blocks in use between debugfs rm and the next allocation."""
        superblock = self.volume.superblock
        removed = [line[3:] for line in self.commands if line.startswith("rm ")]
        if not removed or not superblock.s_feature_ro_compat.value & 0x4000:
            return self.commands, Counter(), set()

        def blocks(inode):
            if inode.has_extents:
                for extent in inode.extents:
                    yield from range(extent.ee_start, extent.ee_start + extent.len)

        targets = {name: set(blocks(self.volume.inode_at(name))) for name in removed}
        remaining = Counter(n for group in targets.values() for n in group)
        # Count by inode, not by directory entry. Files being replaced have
        # one link, and other hard links represent one surviving owner.
        seen = set()
        retained = set()
        for _, inode in tree(self.volume):
            if inode.i_mode.value >> 12 != 8 or inode.i_no in seen:
                continue
            seen.add(inode.i_no)
            for n in set(blocks(inode)):
                if n in remaining:
                    remaining[n] -= 1
                    if remaining[n] < 0:
                        retained.add(n)
        if any(v > 0 for v in remaining.values()):
            raise ValueError("Unresolved ext4 extent ownership")
        live = Counter(n for group in targets.values() for n in group)
        commands, reserved = [], Counter()
        for line in self.commands:
            commands.append(line)
            if line.startswith("rm "):
                for n in sorted(targets[line[3:]]):
                    live[n] -= 1
                    if live[n] or n in retained:
                        commands.append(f"setb {n}")
                        reserved[n] += 1
        return commands, reserved, retained

    def _check_tree(self, result: Volume) -> dict:
        original = {path: member_identity(inode) for path, inode in tree(self.volume)
                    if path not in self.deleted and path not in self.expected}
        counts = Counter()
        for path, inode in tree(result):
            if path in self.expected:
                continue  # Newly written entries are verified separately against their source.
            if original.pop(path, None) != member_identity(inode):
                raise ValueError("Unexpected change in retained tree: " + path)
            counts[inode.i_mode.value >> 12] += 1
        if original:
            raise ValueError("Retained entry missing: " + next(iter(original)))
        return {"retained_files": counts[8], "retained_directories": counts[4],
                "retained_symlinks": counts[10], "unexpected_changes": 0}

    def _account_reserved(self, candidate: Path, reserved: Counter) -> None:
        """debugfs setb marks the bitmap but leaves free counters unchanged."""
        if not reserved:
            return
        groups = Counter()
        with candidate.open("rb") as stream:
            volume = Volume(stream)
            sb = volume.superblock
            if sb.s_first_data_block or sb.s_blocks_per_group > 65535 or sb.s_free_blocks_count_hi:
                raise ValueError("Unsupported ext4 free counter geometry")
            for block, times in reserved.items():
                groups[block // sb.s_blocks_per_group] += times
            free = sb.s_free_blocks_count_lo - sum(groups.values())
            if free < 0:
                raise ValueError("Invalid shared block accounting")
            commands = [f"set_super_value free_blocks_count {free}"]
            for group, count in sorted(groups.items()):
                group_free = volume.group_descriptors[group].bg_free_blocks_count - count
                if group_free < 0:
                    raise ValueError("Invalid shared block group count")
                commands.extend([f"set_bg {group} free_blocks_count {group_free}", f"set_bg {group} checksum calc"])
        (self.work / "counts.txt").write_bytes(("\n".join(commands) + "\n").encode("ascii"))
        tool(self.work, "debugfs", "-w", "-f", "counts.txt", candidate.name)

    def finish(self, grow_mib: int = 0) -> dict:
        """Copy the ext4 region only. AVB metadata must be generated separately at release."""
        candidate = self.work / "candidate.img"
        with self.source.open("rb") as src, candidate.open("xb") as dst:
            src.seek(1024)
            header = src.read(1024)
            if header[56:58] != b"\x53\xef" or struct.unpack_from("<I", header, 24)[0] != 2:
                raise ValueError("Expected 4 KiB ext4")
            length = struct.unpack_from("<I", header, 4)[0] * 4096
            if length > self.source.stat().st_size or length < 4096:
                raise ValueError("Invalid ext4 length")
            src.seek(0)
            left = length
            while left:
                data = src.read(min(4 << 20, left))
                if not data:
                    raise EOFError(self.source.name)
                dst.write(data)
                left -= len(data)
            dst.truncate(length + (grow_mib << 20))
        if grow_mib:
            tool(self.work, "e2fsck", "-fn", candidate.name)
            tool(self.work, "resize2fs", candidate.name)
        commands, reserved, retained = self._guard_shared_blocks()
        (self.work / "edits.txt").write_bytes(("\n".join(commands) + "\n").encode("ascii"))
        tool(self.work, "debugfs", "-w", "-f", "edits.txt", candidate.name)
        self._account_reserved(candidate, reserved)
        log = tool(self.work, "e2fsck", "-fn", candidate.name)
        if "IGNORED" in log or "Fix?" in log or "WARNING" in log:
            raise ValueError("Unresolved ext4 warning: " + log[-1200:])
        with candidate.open("rb") as stream:
            volume = Volume(stream)
            for block in retained:
                if volume.block_read(block) != self.volume.block_read(block):
                    raise ValueError(f"Changed shared data block {block}")
            for path in self.deleted:
                try:
                    volume.inode_at(path)
                except FileNotFoundError:
                    continue
                raise ValueError("Removal failed: " + path)
            for path, (metadata, digest) in self.expected.items():
                inode = volume.inode_at(path)
                if path in self.symlinks:
                    if symlink_attrs(inode) != metadata:
                        raise ValueError("Symlink metadata mismatch: " + path)
                    if inode.readlink() != self.symlinks[path].encode("ascii"):
                        raise ValueError("Symlink target mismatch: " + path)
                    continue
                if attrs(inode, directory=digest is None) != metadata:
                    raise ValueError("Metadata mismatch: " + path)
                if digest is None:
                    continue
                with inode.open() as member:
                    if hashlib.sha256(member.read()).hexdigest() != digest:
                        raise ValueError("Content mismatch: " + path)
            preservation = self._check_tree(volume)
        summary = next((s for s in reversed(log.splitlines()) if " blocks" in s and " files" in s), None)
        return {"bytes": candidate.stat().st_size, "sha256": factory.raw.sha256(candidate),
                "written": sorted(self.expected), "removed": sorted(self.deleted), "tree": preservation,
                "guarded_shared_blocks": len(reserved), "retained_shared_blocks_checked": len(retained),
                "e2fsck": 0, "filesystem": summary, "edited_files_sha256": {
                    path: digest for path, (_, digest) in self.expected.items() if digest is not None}}
