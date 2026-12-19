"""In-memory ARM64 process for the pinned v74 ART compiler on a Windows build host."""

from __future__ import annotations

import errno
import hashlib
import os
import posixpath
import struct
import time
from collections import deque
from dataclasses import dataclass

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_INTR, UC_HOOK_MEM_INVALID
from unicorn import arm64_const as cpu
from art_inputs import ART, RUNTIME, I18N, COMPILER, LINKER, WORK, Inputs, require

PAGE = 4096
MASK = (1 << 64) - 1
MAIN_BASE = 0x5500000000
LD_BASE = 0x7400000000
STACK = 0x7FFF000000
STACK_SIZE = 8 << 20
LIBS = ":".join((ART + "/lib64", RUNTIME + "/lib64/bionic", RUNTIME + "/lib64",
                 I18N + "/lib64", "/apex/com.android.os.statsd/lib64", "/system/lib64", "/system_ext/lib64"))
ENV = ["ANDROID_ROOT=/system", "ANDROID_DATA=/data", "ANDROID_ART_ROOT=" + ART,
       "ANDROID_I18N_ROOT=" + I18N, "ANDROID_TZDATA_ROOT=/apex/com.android.tzdata",
       "LD_LIBRARY_PATH=" + LIBS, "PATH=/system/bin", "TMPDIR=/data/local/tmp"]


def align(n: int) -> int:
    return (n + PAGE - 1) & -PAGE


def word(value: int) -> int:
    return (value & MASK) - (1 << 64) if value & (1 << 63) else value


@dataclass
class File:
    path: str
    data: bytes | bytearray
    pos: int = 0
    flags: int = 0
    mode: int = 0o100644


class Guest:
    """Guest path names are resolved only in the verified ROM or an in-memory output directory."""

    def __init__(self, images: Inputs):
        self.images = images
        self.u = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.u.ctl_set_cpu_model(cpu.UC_CPU_ARM64_MAX)
        self.u.hook_add(UC_HOOK_INTR, self.interrupt)
        self.u.hook_add(UC_HOOK_MEM_INVALID, self.fault)
        self.fd = {i: File("/dev/null", bytearray()) for i in range(3)}
        self.outputs = {}
        self.shared = {}
        self.cache = {}
        self.cursor = 0x7000000000
        self.brk = MAIN_BASE + 0x10000000
        self.trace = deque(maxlen=13)
        self.status = None
        self.maps = {}
        self.reserved = []
        self.tid = 8100
        self.last_tid = self.tid
        self.ready = deque()
        self.waiters = {}
        self.tid_word = {}
        self.blocked = None
        self.finished = False

    def load_elf(self, path: str, base: int) -> tuple[int, int]:
        data = self.images.read(path)
        require(data[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<HH", data, 16) == (3, 183),
                "Expected Android ARM64 PIE")
        entry, phoff = struct.unpack_from("<QQ", data, 24)
        size, count = struct.unpack_from("<HH", data, 54)
        require(size == 56 and phoff == 64, "Unexpected program header layout")
        for index in range(count):
            kind, flags, off, addr, _, n, mem, _ = struct.unpack_from("<II6Q", data, phoff + index * size)
            if kind != 1 or not mem:
                continue
            start = base + (addr & -PAGE)
            length = align(addr + mem) - (addr & -PAGE)
            require(n <= mem and off + n <= len(data) and addr % PAGE == off % PAGE, "ELF bounds")
            self.u.mem_map(start, length, ((flags & 4) >> 2) | (flags & 2) | ((flags & 1) << 2))
            self.u.mem_write(start, data[off & -PAGE:off + n])
            self.maps[start] = (length, path, off & -PAGE)
        return base + entry, count

    def start(self, args: list[str]) -> None:
        entry, count = self.load_elf(COMPILER, MAIN_BASE)
        linker, _ = self.load_elf(LINKER, LD_BASE)
        self.u.mem_map(STACK - STACK_SIZE, STACK_SIZE, 3)
        self.maps[STACK - STACK_SIZE] = (STACK_SIZE, "[stack]", 0)
        sp = STACK

        def push(data: bytes) -> int:
            nonlocal sp
            sp = (sp - len(data)) & -16
            self.u.mem_write(sp, data)
            return sp

        argv = [push(a.encode() + b"\0") for a in args]
        env = [push(e.encode() + b"\0") for e in ENV]
        aux = [3, MAIN_BASE + 64, 4, 56, 5, count, 6, PAGE, 7, LD_BASE, 8, 0, 9, entry,
               11, 2000, 12, 2000, 13, 2000, 14, 2000, 15, push(b"aarch64\0"),
               16, 0x1007fb, 17, 100, 23, 0, 25, push(os.urandom(16)), 26, 0, 31, argv[0], 0, 0]
        frame = [len(args), *argv, 0, *env, 0, *aux]
        self.u.reg_write(cpu.UC_ARM64_REG_SP, push(struct.pack(f"<{len(frame)}Q", *frame)))
        self.u.reg_write(cpu.UC_ARM64_REG_PC, linker)

    def string(self, addr: int) -> str:
        data = bytearray()
        while len(data) < PAGE:
            n = min(128, PAGE - (addr % PAGE))
            buf = self.u.mem_read(addr, n)
            if 0 in buf:
                return (data + buf[:buf.index(0)]).decode()
            data.extend(buf)
            addr += n
        raise ValueError("Guest path too long")

    def path(self, dfd: int, addr: int) -> str:
        name = self.string(addr)
        if not name.startswith("/"):
            start = "/" if dfd & 0xffffffff == 0xffffff9c else self.fd[dfd].path
            name = posixpath.join(start, name)
        return posixpath.normpath(name)

    def file(self, path: str, flags: int = 0) -> File:
        if path == "/proc/self/exe":
            return self.file(COMPILER)
        if path.startswith("/proc/self/fd/"):
            return self.fd[int(path.rsplit("/", 1)[1])]
        if path == "/dev/urandom":
            return File(path, os.urandom(4096), mode=0o20666)
        if path in ("/dev/null", "/dev/zero"):
            return File(path, bytearray(), flags=flags, mode=0o20666)
        if path in ("/", "/data", "/data/local", "/data/local/tmp", WORK, "/apex", "/proc", "/dev"):
            return File(path, b"", mode=0o40755)
        if path in self.outputs:
            if flags & 0x80 and flags & 0x40:
                raise FileExistsError()
            if flags & 0x200:
                self.outputs[path].clear()
            return File(path, self.outputs[path], flags=flags)
        if path.startswith(WORK + "/") and flags & 0x40 and path not in self.images.files:
            self.outputs[path] = bytearray()
            return File(path, self.outputs[path], flags=flags)
        if path == "/proc/self/maps":
            return File(path, self.map_text())
        if path == "/proc/self/stat":
            fields = ["8100", "(dex2oat64)", "R"] + ["0"] * 49
            fields[27] = str(STACK - 2048)
            return File(path, (" ".join(fields) + "\n").encode())
        if path in ("/sys/devices/system/cpu/online", "/sys/devices/system/cpu/possible"):
            return File(path, b"0-7\n")
        if path == "/proc/self/status":
            return File(path, b"Name:\tdex2oat64\nPid:\t8100\nThreads:\t2\nCpus_allowed_list:\t0-7\n")
        if path in self.images.files:
            return File(path, self.images.files[path])
        if path not in self.cache:
            try:
                data = self.images.read(path)
            except IsADirectoryError:
                return File(path, b"", mode=0o40755)
            self.cache[path] = data
        return File(path, self.cache[path], mode=0o100755)

    def stat(self, file: File, dest: int) -> None:
        size = len(file.data)
        index = int.from_bytes(hashlib.sha256(file.path.encode()).digest()[:7], "little")
        data = struct.pack("<QQIIIIQQqIIq", 1, index, file.mode, 1, 0, 0, 0, 0, size,
                           PAGE, 0, (size + 511) // 512)
        self.u.mem_write(dest, data.ljust(128, b"\0"))

    def map_text(self) -> bytes:
        rows = []
        for start, end, prot in self.u.mem_regions():
            flags = "".join(ch if prot & (1 << i) else "-" for i, ch in enumerate("rwx"))
            path, off = "", 0
            for base, (size, name, offset) in reversed(self.maps.items()):
                if base <= start < base + size:
                    path, off = name, offset + start - base
                    break
            rows.append(f"{start:08x}-{end+1:08x} {flags}p {off:08x} 00:00 0 {path}\n")
        return "".join(rows).encode()

    def sync(self, addr: int, size: int, remove: bool = False) -> None:
        """Flush guest MAP_SHARED writes to their in-memory file, including partial pages."""
        for start, (end, file, offset) in list(self.shared.items()):
            lo, hi = max(start, addr), min(end, addr + size)
            if hi <= lo:
                continue
            pos = offset + lo - start
            count = min(hi - lo, len(file.data) - pos)
            if count > 0:
                file.data[pos:pos + count] = self.u.mem_read(lo, count)
            if remove:
                del self.shared[start]
                if start < lo:
                    self.shared[start] = lo, file, offset
                if end > hi:
                    self.shared[hi] = end, file, offset + hi - start

    def unmap(self, addr: int, size: int) -> None:
        self.sync(addr, size, remove=True)
        stop = addr + size
        remains = []
        for lo, hi in self.reserved:
            if lo >= stop or hi <= addr:
                remains.append((lo, hi))
            else:
                if lo < addr:
                    remains.append((lo, addr))
                if hi > stop:
                    remains.append((stop, hi))
        self.reserved = remains
        for start, end, _ in self.u.mem_regions():
            lo, hi = max(addr, start), min(addr + size, end + 1)
            if hi > lo:
                self.u.mem_unmap(lo, hi - lo)

    def mmap(self, addr: int, length: int, prot: int, flags: int, fd: int, offset: int) -> int:
        size = align(length)
        if not size or size > (1 << 31) or offset % PAGE:
            return -errno.ENOMEM
        if flags & 16:
            self.unmap(addr, size)
        elif 0x10000 <= addr < 0x100000000:
            addr = align(addr)
            ranges = self.reserved + [(lo, hi + 1) for lo, hi, _ in self.u.mem_regions()]
            for lo, hi in sorted(ranges):
                if addr + size <= lo:
                    break
                if lo <= addr < hi or addr < lo < addr + size:
                    addr = hi
        elif addr == 0 or addr % PAGE or any(lo < addr + size and addr < hi for lo, hi in self.reserved) or any(addr <= end and start < addr + size
                                            for start, end, _ in self.u.mem_regions()):
            self.cursor -= size + PAGE
            addr = self.cursor
        file = None if flags & 32 else self.fd[fd]
        if file and file.path in self.outputs and flags & 1 and prot & 2:
            self.shared[addr] = addr + size, file, offset
        if file is None and not prot:
            # Scudo and ART reserve large virtual ranges before committing
            # pages. An untouched PROT_NONE reservation has no host backing.
            self.reserved.append((addr, addr + size))
            self.maps[addr] = (size, "", 0)
            return addr
        self.u.mem_map(addr, size, prot & 7)
        if file:
            part = file.data[offset:offset + size]
            if part:
                self.u.mem_write(addr, bytes(part))
        self.maps[addr] = (size, file.path if file else "", offset)
        return addr

    def write(self, fd: int, data: bytes) -> int:
        file = self.fd[fd]
        if not isinstance(file.data, bytearray):
            return -errno.EBADF
        if file.pos > len(file.data):
            file.data.extend(bytes(file.pos - len(file.data)))
        file.data[file.pos:file.pos + len(data)] = data
        file.pos += len(data)
        return len(data)

    def syscall(self, number: int, a: int, b: int, c: int, d: int, e: int, f: int) -> int:
        u = self.u
        if number == 25:
            if a not in self.fd:
                return -errno.EBADF
            if b in (1, 2, 4, 6, 7):
                return 0
            if b == 3:
                return self.fd[a].flags
            if b in (0, 1030):
                new = next(i for i in range(c, 1024) if i not in self.fd)
                self.fd[new] = self.fd[a]
                return new
            return -errno.EINVAL
        if number == 29:
            return -errno.ENOTTY
        if number == 35:
            path = self.path(a, b)
            self.trace.append("unlink " + path)
            if path not in self.outputs:
                return -errno.ENOENT
            del self.outputs[path]
            return 0
        if number == 46:
            data = self.fd[a].data
            if not isinstance(data, bytearray) or b > 256 << 20:
                return -errno.EBADF
            if b > len(data):
                data.extend(bytes(b - len(data)))
            else:
                del data[b:]
            return 0
        if number == 68:
            file = self.fd[a]
            pos, file.pos = file.pos, d
            result = self.write(a, u.mem_read(b, c))
            file.pos = pos
            return result
        if number in (32, 52, 82, 83):
            return 0
        if number in (43, 44):
            u.mem_write(b, struct.pack("<15Q", 0xef53, PAGE, 500000, 20000, 20000, 50000,
                                       30000, 1, 255, PAGE, 0, 0, 0, 0, 0))
            return 0
        if number == 198:
            return -97  # Linux EAFNOSUPPORT, including the optional log daemon.
        if number == 160:
            uts = (b"Linux", b"localhost", b"4.19.157", b"#1 SMP", b"aarch64", b"localdomain")
            u.mem_write(a, b"".join(field.ljust(65, b"\0") for field in uts))
            return 0
        if number in (48, 56, 79):
            path = self.path(a, b)
            self.trace.append(path)
            file = self.file(path, c if number == 56 else 0)
            if number == 79:
                self.stat(file, c)
            if number == 56:
                fd = next(i for i in range(3, 1024) if i not in self.fd)
                self.fd[fd] = file
                return fd
            return 0
        if number == 57:
            if a not in self.fd:
                return -errno.EBADF
            del self.fd[a]
            return 0
        if number == 62:
            file = self.fd[a]
            pos = (0, file.pos, len(file.data))[c] + word(b)
            if pos < 0:
                return -errno.EINVAL
            file.pos = pos
            return pos
        if number in (63, 67):
            file = self.fd[a]
            pos = file.pos if number == 63 else d
            data = file.data[pos:pos+c]
            if data:
                u.mem_write(b, bytes(data))
            if number == 63:
                file.pos += len(data)
            return len(data)
        if number == 64:
            return self.write(a, u.mem_read(b, c))
        if number == 66:
            total = 0
            for ptr, n in struct.iter_unpack("<QQ", u.mem_read(b, c * 16)):
                total += self.write(a, u.mem_read(ptr, n))
            return total
        if number == 78:
            path = self.path(a, b)
            self.trace.append("link " + path)
            if path in ("/proc/self/exe", f"/proc/{self.tid}/exe"):
                name = COMPILER
            elif path.startswith("/proc/self/fd/"):
                name = self.fd[int(path.rsplit("/", 1)[1])].path
            else:
                self.file(path)
                if path not in self.images.aliases:
                    return -errno.EINVAL
                name = self.images.aliases[path]
            data = name.encode()[:d]
            u.mem_write(c, data)
            return len(data)
        if number == 80:
            if a not in self.fd:
                return -errno.EBADF
            self.stat(self.fd[a], b)
            return 0
        if number == 93:
            addr = self.tid_word.pop(self.tid, 0)
            if addr:
                u.mem_write(addr, bytes(4))
                self.wake(addr, 1)
            self.finished = True
            u.emu_stop()
            return 0
        if number == 94:
            self.status = a
            u.emu_stop()
            return 0
        if number == 96:
            self.tid_word[self.tid] = a
            return self.tid
        if number == 220:
            require(a == 0x3d0f00 and self.last_tid < 8300, "Unexpected thread request")
            self.last_tid += 1
            u.mem_write(c, struct.pack("<I", self.last_tid))
            child = u.context_save()
            child.reg_write(cpu.UC_ARM64_REG_X0, 0)
            child.reg_write(cpu.UC_ARM64_REG_SP, b)
            child.reg_write(cpu.UC_ARM64_REG_TPIDR_EL0, d)
            self.tid_word[self.last_tid] = e
            self.ready.append((self.last_tid, child))
            return self.last_tid
        if number == 98:
            op = b & 127
            if op in (1, 10):
                return self.wake(a, c)
            if op in (3, 4):
                if op == 4 and struct.unpack("<I", u.mem_read(a, 4))[0] != f & 0xffffffff:
                    return -errno.EAGAIN
                count = self.wake(a, c)
                pending = self.waiters.get(a)
                if pending:
                    target = self.waiters.setdefault(e, deque())
                    for _ in range(min(d, len(pending))):
                        target.append(pending.popleft())
                        count += 1
                return count
            if op in (0, 9):
                if struct.unpack("<I", u.mem_read(a, 4))[0] != c & 0xffffffff:
                    return -errno.EAGAIN
                self.blocked = a
                u.emu_stop()
                return 0
        if number == 124:
            u.emu_stop()
            return 0
        if number == 17:
            u.mem_write(a, b"/\0")
            return 2
        if number == 169:
            if a:
                sec, ns = divmod(time.time_ns(), 10**9)
                u.mem_write(a, struct.pack("<QQ", sec, ns // 1000))
            return 0
        if number == 168:
            u.mem_write(a, struct.pack("<QQQQQQQQQQH6xQQI4x", 3600, 0, 0, 0, 6 << 30,
                                       3 << 30, 0, 0, 0, 0, 1, 0, 0, 1))
            return 0
        if number == 113:
            u.mem_write(b, struct.pack("<QQ", *divmod(time.time_ns() if a == 0 else time.monotonic_ns(), 10**9)))
            return 0
        if number == 123:
            u.mem_write(c, struct.pack("<Q", 0xff))
            return 8
        if number == 167 and a in (55, 56):
            return -errno.EINVAL  # The virtual kernel has no tagged address ABI.
        if number == 233:
            # MADV_DONTNEED discards dirty anonymous pages. Bionic uses it
            # when recycling calloc storage for its ZIP name hash tables.
            if c == 4 and b:
                for lo, hi, _ in u.mem_regions():
                    start = max(a, lo)
                    end = min(a + align(b), hi + 1)
                    if start >= end:
                        continue
                    for base, (size, path, off) in reversed(self.maps.items()):
                        if base <= start < base + size:
                            if not path:
                                for ptr in range(start, end, 1 << 20):
                                    u.mem_write(ptr, bytes(min(end - ptr, 1 << 20)))
                            break
            return 0
        if number in (99, 120, 132, 134, 135, 167):
            return 0
        if number == 172:
            return 8100
        if number == 178:
            return self.tid
        if number == 173:
            return 1
        if number in (174, 175, 176, 177):
            return 2000
        if number == 214:
            if self.brk < a < MAIN_BASE + 0x20000000:
                if align(a) > align(self.brk):
                    u.mem_map(align(self.brk), align(a) - align(self.brk), 3)
                self.brk = a
            return self.brk
        if number == 215:
            self.unmap(a, align(b))
            return 0
        if number == 216:
            prev = next((prot for lo, hi, prot in u.mem_regions() if lo <= a <= hi), None)
            if prev is None or d not in (1, 3):
                return -errno.EINVAL
            data = bytes(u.mem_read(a, min(b, c)))
            self.unmap(a, align(b))
            target = self.mmap(e if d == 3 else 0, c, prev, 0x32 if d == 3 else 0x22, -1, 0)
            u.mem_write(target, data)
            return target
        if number == 222:
            return self.mmap(a, b, c, d, e, f)
        if number == 227:
            self.sync(a, b)
            if any(lo <= a < hi for lo, hi in self.reserved):
                return 0
            return 0 if any(lo <= a <= hi for lo, hi, _ in u.mem_regions()) else -errno.ENOMEM
        if number == 226:
            end = a + align(b)
            ptr = a
            for lo, hi, _ in sorted(u.mem_regions()):
                if lo >= end or hi < ptr:
                    continue
                if ptr < lo:
                    if not any(x <= ptr and y >= lo for x, y in self.reserved):
                        return -errno.ENOMEM
                    u.mem_map(ptr, lo - ptr, c & 7)
                    ptr = lo
                size = min(hi + 1, end) - ptr
                u.mem_protect(ptr, size, c & 7)
                ptr += size
            if ptr < end:
                if not any(x <= ptr and y >= end for x, y in self.reserved):
                    return -errno.ENOMEM
                u.mem_map(ptr, end - ptr, c & 7)
            return 0
        if number == 163:
            limit = {3: STACK_SIZE, 7: 1024}.get(a, MASK)
            u.mem_write(b, struct.pack("<QQ", limit, limit))
            return 0
        if number == 165:
            u.mem_write(b, bytes(144))
            return 0
        if number == 283:
            return 0 if not a else -errno.EINVAL
        if number == 261:
            if d:
                limit = {3: STACK_SIZE, 7: 1024}.get(b, MASK)
                u.mem_write(d, struct.pack("<QQ", limit, limit))
            return 0
        if number == 278:
            u.mem_write(a, os.urandom(b))
            return b
        raise RuntimeError(f"Unsupported syscall {number}")

    def fault(self, uc, access, address, size, value, data):
        self.trace.append(f"memory fault {access}: {address:x}/{size}")
        return False

    def interrupt(self, uc, kind, data):
        pc = uc.reg_read(cpu.UC_ARM64_REG_PC)
        if kind != 2:
            raise RuntimeError(f"Exception {kind} at {pc:x}")
        number = uc.reg_read(cpu.UC_ARM64_REG_X8)
        args = [uc.reg_read(cpu.UC_ARM64_REG_X0 + i) for i in range(6)]
        if number != 113:
            self.trace.append(f"{number}: " + " ".join(f"{v:x}" for v in args))
        try:
            result = self.syscall(number, *args)
        except FileNotFoundError:
            result = -errno.ENOENT
        except FileExistsError:
            result = -errno.EEXIST
        uc.reg_write(cpu.UC_ARM64_REG_X0, result & MASK)
        # Save context only at a completed system call. Interrupting translated
        # blocks with an asynchronous timer can leave partial register updates.
        if time.monotonic() >= self.switch_at:
            uc.emu_stop()

    def wake(self, key: int, count: int) -> int:
        queue = self.waiters.get(key)
        if not queue:
            return 0
        n = min(count, len(queue))
        for _ in range(n):
            self.ready.append(queue.popleft())
        return n

    def run(self, args: list[str]):
        self.start(args)
        self.ready.append((self.tid, self.u.context_save()))
        started = time.monotonic()
        deadline = started + 7200
        report_at = started + 60
        while self.status is None and time.monotonic() < deadline:
            if not self.ready:
                raise RuntimeError("Guest deadlock: " + str([hex(a) for a, q in self.waiters.items() if q]))
            self.tid, context = self.ready.popleft()
            self.u.context_restore(context)
            self.blocked = None
            self.finished = False
            self.switch_at = time.monotonic() + (0.15 if self.ready else 1.0)
            self.u.emu_start(self.u.reg_read(cpu.UC_ARM64_REG_PC), 0, timeout=120000000)
            if time.monotonic() - self.switch_at > 115:
                raise TimeoutError("ARM64 guest did not reach a syscall boundary")
            if time.monotonic() >= report_at:
                sizes = {path.rsplit("/", 1)[-1]: len(buf) for path, buf in self.outputs.items()}
                print("dex2oat64", int(time.monotonic() - started), "s", "tid", self.tid,
                      "pc", hex(self.u.reg_read(cpu.UC_ARM64_REG_PC)), sizes, flush=True)
                report_at += 60
            if not self.finished:
                queue = self.ready if self.blocked is None else self.waiters.setdefault(self.blocked, deque())
                queue.append((self.tid, self.u.context_save()))
        self.sync(0, MASK)
        return self.status
