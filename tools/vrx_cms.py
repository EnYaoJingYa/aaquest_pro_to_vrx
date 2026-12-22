"""Bind the original v74 CMS foreground scan to the board's single command owner."""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from vrx_abi import needed
from vrx_android_libs import bionic
from vrx_ext4 import attrs
from vrx_guest import File, Guest
from vrx_hidl import headers
from vrx_native import SOURCE, ndk
from vrx_sensor_start import called_import, imports
from vrx_sources import PRO, Q2

CMS = "/lib64/libcmsservice-headset.so"
CLIENT = "/lib64/libvrx_pair_client.so"
CMS_ANDROID = "/system_ext" + CMS
CLIENT_ANDROID = "/system_ext" + CLIENT
PROBE_ANDROID = "/system/bin/vrx-cms-probe"
WRAPPER = "libvrsensors-hidlwrapper.so"
TRANSPORT = "vendor.oculus.hardware.sensors@1.0.so"
ENTRY = 0x153640
CACHE = 0x1630c0
CALLS = (0xa8908, 0xa8ee4)


def build_client(work: Path, sources, includes=None) -> bytes:
    """Use only Pro platform libraries, never link this client against the board."""
    if includes is None:
        includes = headers(sources, work)
    libs = work / "cms"
    libs.mkdir()
    links = []
    for name in (TRANSPORT, WRAPPER, "libhidlbase.so", "libutils.so", "libc++.so"):
        part, prefix = ("system_ext", "") if name in (TRANSPORT, WRAPPER) else ("system", "/system")
        path = libs / name
        path.write_bytes(sources.read(PRO, part, prefix + "/lib64/" + name))
        links.append(path)
    output = libs / Path(CLIENT).name
    tools = ndk.SDK / ndk.LLVM / "bin"
    args = [tools / "clang++.exe", "--target=aarch64-linux-android32", "-std=c++20", "-O2",
            "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-fno-exceptions", "-nostdinc++", "-nostdlib++",
            "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H", "-fPIC", "-shared",
            "-Wl,--no-undefined,-z,relro,-z,now,--pack-dyn-relocs=none,-soname," + output.name,
            *includes, "-I", SOURCE, SOURCE / "vrx_pair_client.cpp", SOURCE / "vrx_cms.cpp",
            *links, "-o", output]
    subprocess.run(args, cwd=work, check=True, timeout=300, env=dict(os.environ, TMP=str(work), TEMP=str(work)))
    data = output.read_bytes()
    deps = set(needed(data))
    if not {WRAPPER, TRANSPORT} <= deps or deps - {p.name for p in links} - {"libc.so", "libdl.so", "libm.so"}:
        raise ValueError("Unexpected CMS scan client dependencies")
    return data


def build_probe(work: Path, sources, includes) -> bytes:
    """Build the offline Android process that loads the patched CMS library."""
    libs = work / "cms"
    if not libs.is_dir():
        raise ValueError("Build the CMS client before the Android probe")
    for name in ("libfmq.so", "libbase.so", "libcutils.so", "liblog.so"):
        path = libs / name
        if not path.exists():
            path.write_bytes(sources.read(PRO, "system", "/system/lib64/" + name))
    output = work / Path(PROBE_ANDROID).name
    tools = ndk.SDK / ndk.LLVM / "bin"
    links = [libs / name for name in (
        WRAPPER, TRANSPORT, "libfmq.so", "libhidlbase.so", "libutils.so",
        "libcutils.so", "libbase.so", "libc++.so", "liblog.so")]
    args = [tools / "clang++.exe", "--target=aarch64-linux-android30", "-std=c++20", "-O2",
            "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-fno-exceptions", "-nostdinc++",
            "-nostdlib++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H", "-fPIE", "-pie",
            "-Wl,--no-undefined,-z,relro,-z,now,--pack-dyn-relocs=none,--export-dynamic",
            *includes, "-I", SOURCE,
            Path(__file__).with_name("vrx_cms_probe.cpp"),
            Path(__file__).with_name("vrx_cms_factory_call.S"),
            *links, "-ldl", "-lm", "-o", output]
    subprocess.run(args, cwd=work, check=True, timeout=300,
                   env=dict(os.environ, TMP=str(work), TEMP=str(work)))
    data = output.read_bytes()
    import vrx_abi
    required, exported = vrx_abi.symbols(data)
    manager = "_ZN7android8hardware21defaultServiceManagerEv"
    if manager not in exported or manager in required:
        raise ValueError("Offline probe cannot interpose the HIDL service manager")
    deps = set(needed(data))
    if CLIENT_ANDROID.rsplit("/", 1)[-1] in deps or CMS_ANDROID.rsplit("/", 1)[-1] in deps:
        raise ValueError("CMS and its client must be loaded lazily by the probe")
    return data


def _resolve_library(sources, name: str) -> bytes | None:
    """Find one Pro library in a fixed, locked partition search order."""
    for partition, base in (("system", "/system/lib64/"),
                            ("system_ext", "/lib64/"),
                            ("product", "/lib64/"),
                            ("odm", "/lib64/"),
                            ("vendor", "/lib64/"),
                            ("system_ext", "/lib64/hw/"),
                            ("system", "/system/lib64/hw/"),
                            ("vendor", "/lib64/hw/")):
        path = base + name
        try:
            sources.volume(PRO, partition).inode_at(path)
        except (FileNotFoundError, KeyError):
            continue
        return sources.read(PRO, partition, path)
    return None


def _section(data: bytearray, wanted: str) -> tuple[int, int]:
    """Read one ELF64 section range for a fail-closed replay assertion."""
    offset, = struct.unpack_from("<Q", data, 40)
    size, count, strings_index = struct.unpack_from("<HHH", data, 58)
    sections = list(struct.iter_unpack("<II4QIIQQ", data[offset:offset + size * count]))
    names_header = sections[strings_index]
    names = data[names_header[4]:names_header[4] + names_header[5]]
    for section in sections:
        start = section[0]
        name = names[start:names.index(b"\0", start)].decode("ascii")
        if name == wanted:
            return section[4], section[5]
    raise ValueError("Missing ELF section: " + wanted)


def _skip_perfetto_static_init(files: dict[str, bytes]) -> None:
    """Keep the single-threaded guest deterministic; Perfetto is not a pairing dependency."""
    path = "/system/lib64/libperfettoutils.so"
    data = bytearray(files[path])
    init, size = _section(data, ".init_array")
    if size != 8 or struct.unpack_from("<Q", data, init)[0] != 0xc1cb8:
        raise ValueError("Unexpected Perfetto static initializer")
    if bytes(data[0xc1cb8:0xc1cc0]) != bytes.fromhex("ff0302d1fd7b06a9"):
        raise ValueError("Unexpected Perfetto initializer instructions")
    # The stock initializer starts a tracing worker and waits for it. This
    # process only validates the controller scan; tracing is not exercised.
    data[0xc1cb8:0xc1cbc] = bytes.fromhex("c0035fd6")
    files[path] = bytes(data)


def runtime_files(sources, cms: bytes, client: bytes | None,
                  *, skip_perfetto_init: bool = False) -> dict[str, bytes]:
    """Stage the Pro userspace closure without using host paths or linker configs."""
    files = bionic(sources)
    files[CMS_ANDROID] = cms
    if client is not None:
        files[CLIENT_ANDROID] = client
    pending = [CMS_ANDROID]
    if client is not None:
        pending.append(CLIENT_ANDROID)
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        data = files[path]
        for name in needed(data):
            if name in {"libc.so", "libm.so", "libdl.so", "libdl_android.so"}:
                continue
            target = "/system/lib64/" + name
            if target in files:
                if target not in seen:
                    pending.append(target)
                continue
            found = _resolve_library(sources, name)
            if found is None:
                raise ValueError("Missing Pro CMS dependency: " + name)
            files[target] = found
            pending.append(target)
    if skip_perfetto_init:
        if "/system/lib64/libperfettoutils.so" not in files:
            raise ValueError("Perfetto tracing library was not staged")
        _skip_perfetto_static_init(files)
    return files


class CmsGuest(Guest):
    """Bionic guest with only the CMS scan wait and local HIDL init modeled."""

    def __init__(self, files: dict[str, bytes]):
        super().__init__(files, PROBE_ANDROID)
        self.fd[3] = File("/cms-markers", bytearray())
        self.empty_scans = 0
        self.binder_initialized = False
        self.client_opened_at_marker: dict[str, bool] = {}

    def write(self, fd: int, data: bytes) -> int:
        if fd == 3:
            for byte in data:
                self.client_opened_at_marker[chr(byte)] = CLIENT_ANDROID in self.opened
        return super().write(fd, data)

    def syscall(self, number: int, a: int, b: int, c: int, d: int, e: int, f: int) -> int:
        if number == 73 and not a and not b and c:
            delay = struct.unpack("<qq", self.u.mem_read(c, 16))
            if delay != (0, 10_000_000):
                raise ValueError("Unexpected CMS scan wait: " + repr(delay))
            self.empty_scans += 1
            return 0
        if number == 56 and self.path(a, b) == "/dev/hwbinder":
            fd = next(i for i in range(9, 90) if i not in self.fd)
            self.fd[fd] = File("/dev/hwbinder", b"", flags=c, mode=0o20666)
            return fd
        if number == 29 and a in self.fd and self.fd[a].path == "/dev/hwbinder":
            if b == 0xc0046209:
                self.u.mem_write(c, struct.pack("<i", 8))
                self.binder_initialized = True
                return 0
            if b == 0x40046205:
                return 0
            if b == 0xc0306201:
                raise ValueError("Unexpected remote Binder transaction in CMS probe")
            return -errno.ENOTTY
        return super().syscall(number, a, b, c, d, e, f)


def exercise_android(work: Path, sources, cms: bytes, client: bytes,
                     includes=None) -> dict:
    """Load the patched CMS and drive its stock wrapper in an Android ARM64 guest."""
    if includes is None:
        includes = headers(sources, work)
        client = build_client(work, sources, includes)
    probe = build_probe(work, sources, includes)
    files = runtime_files(sources, cms, client, skip_perfetto_init=True)
    files[PROBE_ANDROID] = probe
    guest = CmsGuest(files)
    status = guest.run([])
    if status:
        print(list(guest.trace), guest.stderr[-800:])
        raise ValueError(f"CMS Android replay failed at step {status}")
    if guest.client_opened_at_marker != {"C": False, "S": True}:
        raise ValueError(
            "CMS client was not loaded lazily: " + repr(guest.client_opened_at_marker))
    if not guest.binder_initialized:
        raise ValueError("Bionic HIDL initialization was not reached")
    if guest.empty_scans < 2:
        raise ValueError("CMS scan did not exercise the empty-list wait")
    if CLIENT_ANDROID not in guest.opened or CMS_ANDROID not in guest.opened:
        raise ValueError("CMS or client was not loaded by the Android linker")
    return {"android_elf_load": True, "bionic_linker": True,
            "patched_cms_loaded": True, "client_lazy_loaded": True,
            "client_opened_at_cms_load": guest.client_opened_at_marker["C"],
            "client_opened_after_factory": guest.client_opened_at_marker["S"],
            "empty_scan_waits": guest.empty_scans,
            "valid_scan_objects": 2, "rejected_filters_before_radio": 6,
            "bound_slot_rejected": True,
            "management_scan": True, "management_pair": True,
            "management_unpair_denied": True, "management_dmm_denied": True,
            "management_dispose": True, "pending_ticket_cancelled": True,
            "perfetto_static_init_skipped_for_guest": True,
            "binder_service_simulated": True, "hwservicemanager_verified": False,
            "runtime_linker_namespace_verified": False, "device_verified": False}


def assemble(work: Path) -> bytes:
    tools = ndk.SDK / ndk.LLVM / "bin"
    args = [tools / "clang.exe", "--target=aarch64-linux-android32", "-c",
            SOURCE / "vrx_cms_entry.S", "-o", "-"]
    obj = subprocess.check_output(args, cwd=work, timeout=90, env=dict(os.environ, TMP=str(work), TEMP=str(work)))
    offset, = struct.unpack_from("<Q", obj, 40)
    sections = list(struct.iter_unpack("<II4QIIQQ", obj[offset:]))
    if any(s[1] in (4, 9) for s in sections):
        raise ValueError("The CMS entry must be position independent with no relocations")
    text, = (s for s in sections if s[1] == 1 and s[2] == 6)
    return obj[text[4]:text[4]+text[5]]


def redirect(original: bytes, code: bytes) -> bytes:
    if hashlib.sha256(original).hexdigest() != "3c15d24c275a14ce5de98900646d71a1ab91a93bc35ccebd923a7a52e4e36d8e":
        raise ValueError("Unsupported v74 ControllerGlue")
    data = bytearray(original)
    if not 120 < len(code) <= 0x154000-ENTRY or any(data[ENTRY:ENTRY+len(code)]):
        raise ValueError("No space for CMS entry")
    if struct.unpack_from("<I", data, 0xa86f0)[0] != 0xaa0103f3:
        raise ValueError("Unexpected ControllerGlue entry prologue")
    if any(struct.unpack_from("<I", data, site)[0] != 0xd63f0120 for site in CALLS):
        raise ValueError("Unexpected ControllerGlue management call")
    # Use only unused tail bytes of the existing RX page. Allocate 16
    # zero-fill bytes past the original writable segment, never code in RW.
    count, = struct.unpack_from("<H", data, 56)
    headers_at = range(64, 64+56*count, 56)
    loads = []
    for pos in headers_at:
        kind, flags, offset, vaddr, _, filesz, memsz, _ = struct.unpack_from(
            "<IIQQQQQQ", data, pos)
        if kind != 1:
            continue
        loads.append((flags, offset, vaddr, filesz, memsz))
    for boundary, extra in ((ENTRY, len(code)), (CACHE, 16)):
        if any(vaddr < boundary + extra and vaddr + max(filesz, memsz) > boundary
               for _, _, vaddr, filesz, memsz in loads):
            raise ValueError("Injected CMS range overlaps another load segment")
    for flags, end, extra in ((5, ENTRY, len(code)), (6, CACHE, 16)):
        pos, = (p for p in headers_at if struct.unpack_from("<II", data, p) == (1, flags)
                and sum(struct.unpack_from("<Q", data, p+i)[0] for i in (16, 40)) == end)
        if flags == 5:
            offset, pvaddr = struct.unpack_from("<QQ", data, pos+8)
            if offset != pvaddr:
                raise ValueError("Unsupported non-identity CMS RX segment")
        memory, = struct.unpack_from("<Q", data, pos+40)
        struct.pack_into("<Q", data, pos+40, memory+extra)
        if flags == 5:
            struct.pack_into("<Q", data, pos+32, memory+extra)
    data[ENTRY:ENTRY+len(code)] = code
    struct.pack_into("<I", data, 0xa86f0, 0x14000000 | ((ENTRY-0xa86f0)//4))
    for pc in CALLS:
        struct.pack_into("<I", data, pc, 0x94000000 | ((ENTRY+12-pc)//4))
    return bytes(data)


def exercise(data: bytes) -> dict:
    """Run both ARM64 calls at two load biases and intercept only the loader and client boundaries."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import (UC_ARM64_REG_X0 as x0, UC_ARM64_REG_X19 as x19, UC_ARM64_REG_X30 as lr,
                                    UC_ARM64_REG_PC as pc, UC_ARM64_REG_SP as sp)

    slots = dict(imports(data))
    for call, name in ((0x9b1ac, "__cxa_guard_acquire"), (0x9b200, "__cxa_guard_release"),
                       (0x9c1a0, "dlopen"), (0x9c080, "dlsym")):
        if called_import(data, slots, call) != name:
            raise ValueError("Unexpected CMS loader ABI")
    for bias in (0, 0x2800000):
        for failure in ("", "dlopen", "dlsym", "client"):
            cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            cpu.mem_map(bias+0xa8000, 0x1000)
            cpu.mem_write(bias+0xa8000, data[0xa8000:0xa9000])
            cpu.mem_map(bias+0x152000, 0x2000)
            cpu.mem_write(bias+0x152000, data[0x152000:0x154000])
            cpu.mem_map(bias+0x163000, 0x1000)
            cpu.mem_map(0x4100000, 0x3000)
            stack, filter_ptr, client, wrapper = 0x4101000, 0x4101500, 0x4102000, 0x4102080

            def run(start, stop):
                cpu.emu_start(start, stop, count=20)
                if cpu.reg_read(pc) != stop:
                    raise ValueError(f"Unexpected CMS dispatch at {cpu.reg_read(pc):x}")

            def call(start, target, result, *arguments):
                run(start, target)
                if tuple(cpu.reg_read(x0+i) for i in range(len(arguments))) != arguments:
                    raise ValueError(f"Incorrect arguments to CMS target {target:x}")
                for i in range(18):
                    cpu.reg_write(x0+i, 0x55555555)
                cpu.reg_write(x0, result)
                return cpu.reg_read(lr)

            for index, site in enumerate(CALLS):
                cpu.reg_write(sp, stack)
                cpu.reg_write(x0+1, filter_ptr)
                run(bias+0xa86f0, bias+0xa86f4)
                if cpu.reg_read(x19) != filter_ptr:
                    raise ValueError("Lost ControllerGlue filter register")
                duration = (60000, 15000)[index]
                cpu.mem_write(stack+32, struct.pack("<Q", duration))
                cpu.mem_write(stack+0x70, bytes([255])*8)
                cpu.reg_write(x0+8, stack+0x70)
                at = call(bias+site, bias+0x152070, 1-index, bias+CACHE)
                if index == 0:
                    at = call(at, bias+0x1521e0, 0 if failure == "dlopen" else 7,
                              bias+data.index(b"/system_ext" + CLIENT.encode() + b"\0", ENTRY), 2)
                    if failure != "dlopen":
                        at = call(at, bias+0x1521b0, 0 if failure == "dlsym" else client, 7,
                                  bias+data.index(b"vrx_open_scan_v74\0", ENTRY))
                    at = call(at, bias+0x152090, 0, bias+CACHE)
                if failure not in ("dlopen", "dlsym"):
                    at = call(at, client, 0 if failure else wrapper, filter_ptr, duration)
                run(at, bias+site+4)
                if cpu.reg_read(sp) != stack or cpu.mem_read(stack+0x70, 8) != struct.pack("<Q", 0 if failure else wrapper):
                    raise ValueError("Invalid ControllerGlue management object")
    return {"scan_calls": list(CALLS), "replayed": 16, "loader_simulated": True,
            "binder_verified": False, "controller_firmware_updated": False}


def install(fs, sources) -> dict:
    ndk.verify_local()
    original = fs.original(CMS)
    if original != sources.read(Q2, "system_ext", CMS):
        raise ValueError("Quest 2 and Pro scan filters differ")
    with tempfile.TemporaryDirectory(dir=fs.work, prefix="scan-") as directory:
        work = Path(directory)
        includes = headers(sources, work)
        client = build_client(work, sources, includes)
        cms = redirect(original, assemble(work))
        android = exercise_android(work, sources, cms, client, includes)
    result = exercise(cms)
    result["android_replay"] = android
    fs.write(CMS, cms)
    fs.write(CLIENT, client, attrs(fs.volume.inode_at(CMS)))
    result["client_sha256"] = hashlib.sha256(client).hexdigest()
    return result


def inspect(fs, sources, resolver) -> dict:
    from vrx_abi import symbols

    original = sources.read(PRO, "system_ext", CMS)
    cms = fs.read("", "system_ext", CMS)
    client = fs.read("", "system_ext", CLIENT)
    end = cms.index(b"vrx_open_scan_v74\0", ENTRY, 0x154000) + len(b"vrx_open_scan_v74\0")
    if (cms != redirect(original, cms[ENTRY:end]) or
            attrs(fs.volume("", "system_ext").inode_at(CLIENT)) != attrs(fs.volume("", "system_ext").inode_at(CMS))):
        raise ValueError("Unexpected CMS changes or scan client metadata")
    deps = resolver.inspect(client)
    expected = {TRANSPORT, WRAPPER, "libc++.so", "libutils.so", "libhidlbase.so", "libm.so", "libdl.so", "libc.so"}
    if (deps["unresolved"] or deps["name_only"] or deps["missing_libraries"]
            or set(deps["direct_dependencies"]) != expected or "vrx_open_scan_v74" not in symbols(client)[1]):
        raise ValueError(f"Unresolved scan client ABI: {deps}")
    return {**exercise(cms), "client_sha256": hashlib.sha256(client).hexdigest(), "dependencies": deps}
