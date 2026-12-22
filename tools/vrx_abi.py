"""Check direct ARM and ARM64 ELF imports against versioned exports in the assembled filesystem."""
from __future__ import annotations

import io
import re
import struct
import zipfile

from ext4 import Volume


def bits(data: bytes) -> int:
    """Accept only matching Android little-endian ARM class and machine pairs."""
    if len(data) >= 64 and data[:4] == b"\x7fELF" and data[5] == 1:
        machine, = struct.unpack_from("<H", data, 18)
        if (data[4], machine) == (1, 40):
            return 32
        if (data[4], machine) == (2, 183):
            return 64
    raise ValueError("Expected a little-endian ARM or AArch64 ELF")


def needed(data: bytes) -> list[str]:
    """Read DT_NEEDED via program headers, including stripped binaries."""
    wide = bits(data) == 64
    table, = struct.unpack_from("<Q", data, 32) if wide else struct.unpack_from("<I", data, 28)
    stride, count = struct.unpack_from("<HH", data, 54 if wide else 42)
    if stride != (56 if wide else 32) or table + stride * count > len(data):
        raise ValueError("Invalid ELF header table")
    loads, names = [], []
    address = length = None
    for index in range(count):
        pos = table + index * stride
        if wide:
            kind, _, offset, va, _, size, _, _ = struct.unpack_from("<II6Q", data, pos)
        else:
            kind, offset, va, _, size, _, _, _ = struct.unpack_from("<8I", data, pos)
        if offset + size > len(data):
            raise ValueError("Truncated ELF binary")
        if kind == 1:
            loads.append((offset, va, size))
        elif kind == 2:
            for tag, value in struct.iter_unpack("<QQ" if wide else "<II", data[offset:offset+size]):
                if tag == 0:
                    break
                if tag == 1:
                    names.append(value)
                elif tag == 5:
                    address = value
                elif tag == 10:
                    length = value
    if address is not None and length:
        for offset, va, size in loads:
            if va <= address and address + length <= va + size:
                start = address - va + offset
                strings = data[start:start+length]
                result = [strings[n:strings.index(b"\0", n)].decode("ascii") for n in names]
                if not all(re.fullmatch(r"[a-zA-Z0-9_.@+-]+", name) for name in result):
                    raise ValueError("Unexpected DT_NEEDED name")
                return result
    raise ValueError("No file-backed dynamic string table")


def symbols(data: bytes, *, version_sources: dict | None = None):
    """Read public definitions and required imports, respecting GNU symbol versions."""
    wide = bits(data) == 64
    offset, = struct.unpack_from("<Q", data, 40) if wide else struct.unpack_from("<I", data, 32)
    size, count, shstr = struct.unpack_from("<HHH", data, 58 if wide else 46)
    if not count or size != (64 if wide else 40) or offset + size * count > len(data) or shstr >= count:
        raise ValueError("Malformed ELF sections")
    headers = list(struct.iter_unpack("<II4QIIQQ" if wide else "<10I", data[offset:offset+size*count]))

    def read(index):
        start, n = headers[index][4:6]
        if start + n > len(data):
            raise ValueError("Truncated ELF section")
        return data[start:start+n]

    names = read(shstr)

    def string(table, start):
        return table[start:table.index(b"\0", start)].decode("ascii")

    sections = {string(names, h[0]): i for i, h in enumerate(headers)}
    dynsym = sections[".dynsym"]
    entries = read(dynsym)
    strings = read(headers[dynsym][6])
    versions = read(sections[".gnu.version"]) if ".gnu.version" in sections else None
    labels, libraries = {}, {}
    for kind in (".gnu.version_r", ".gnu.version_d"):
        if kind not in sections:
            continue
        table = read(sections[kind])
        pos = 0
        while True:
            if kind.endswith("_r"):
                _, n, library, aux, step = struct.unpack_from("<HHIII", table, pos)
                for _ in range(n):
                    _, _, idx, name, delta = struct.unpack_from("<IHHII", table, pos + aux)
                    labels[idx & 0x7fff] = string(strings, name)
                    if version_sources is not None:
                        libraries[idx & 0x7fff] = string(strings, library)
                    aux += delta
            else:
                _, _, idx, _, _, aux, step = struct.unpack_from("<HHHHIII", table, pos)
                name, = struct.unpack_from("<I", table, pos + aux)
                labels[idx & 0x7fff] = string(strings, name)
            if not step:
                break
            pos += step
    imports, exports = set(), set()
    for i, record in enumerate(struct.iter_unpack("<IBBHQQ" if wide else "<IIIBBH", entries)):
        if wide:
            name, info, visibility, section, _, _ = record
        else:
            name, _, _, info, visibility, section = record
        if not name or info >> 4 not in (1, 2):
            continue
        key = string(strings, name)
        version = struct.unpack_from("<H", versions, i * 2)[0] if versions else 1
        idx = version & 0x7fff
        qualified = key + "@" + labels[idx] if idx > 1 else key
        if not section:
            if info >> 4 == 1:
                imports.add(qualified)
                if version_sources is not None and idx > 1:
                    source = libraries[idx]
                    if version_sources.setdefault(qualified, source) != source:
                        raise ValueError("Ambiguous ELF version owner: " + qualified)
        elif visibility & 3 in (0, 3) and idx:
            exports.add(qualified)
            if not version & 0x8000:
                exports.add(key)
    return imports, exports


def payload(fs, name):
    """Open the read-only APEX payload. It need not be extracted on the host."""
    from partition_formats import protobuf

    package = "/system/apex/" + name + ".apex"
    with zipfile.ZipFile(io.BytesIO(fs.read("", "system", package))) as archive:
        manifest = protobuf(archive.read("apex_manifest.pb"))
        if manifest[1] != [name.encode()]:
            raise ValueError("Unexpected APEX identity: " + package)
        provided = {lib.decode("ascii") for lib in manifest.get(7, ())}
        return Volume(io.BufferedReader(io.BytesIO(archive.read("apex_payload.img")))), provided


class Imports:
    """Probe one candidate per soname in each namespace, caching only symbol names."""

    def __init__(self, fs):
        self.fs = fs
        self.runtime, _ = payload(fs, "com.android.runtime")
        self.vndk, _ = payload(fs, "com.android.vndk.v30")
        self.art = None
        with self.vndk.inode_at("/etc/llndk.libraries.30.txt").open() as stream:
            self.llndk = set(stream.read().decode().splitlines())
        self.cache = {}

    def provider(self, vendor, name, width):
        lib = "/lib64/" if width == 64 else "/lib/"
        if name in ("libc.so", "libm.so", "libdl.so"):
            path = lib + "bionic/" + name
            return "/apex/com.android.runtime" + path, self.runtime.inode_at(path)
        if not vendor and name in {"libnativeloader.so", "libsigchain.so"}:
            if self.art is None:
                self.art = payload(self.fs, "com.android.art")
            volume, provided = self.art
            if name not in provided:
                raise ValueError("ART does not publish " + name)
            return "/apex/com.android.art" + lib + name, volume.inode_at(lib + name)
        if vendor and name not in self.llndk:
            locations = [("/vendor", self.fs.volume("", "vendor"), lib),
                         ("/vendor", self.fs.volume("", "vendor"), lib + "hw/"),
                         ("/apex/com.android.vndk.v30", self.vndk, lib)]
        else:
            locations = [("", self.fs.volume("", "system"), "/system" + lib)]
            if not vendor:
                locations.append(("/system_ext", self.fs.volume("", "system_ext"), lib))
        for prefix, volume, directory in locations:
            try:
                return prefix + directory + name, volume.inode_at(directory + name)
            except FileNotFoundError:
                continue
        return None, None

    def inspect(self, executable: bytes, vendor=False) -> dict:
        width = bits(executable)
        required, _ = symbols(executable)
        providers = {}
        definitions = set()
        for name in needed(executable):
            key = vendor, name, width
            if key not in self.cache:
                path, node = self.provider(vendor, name, width)
                exports = set()
                if node is not None:
                    with node.open() as stream:
                        data = stream.read()
                        if bits(data) != width:
                            raise ValueError("Wrong library architecture: " + path)
                        exports = symbols(data)[1]
                self.cache[key] = path, exports
            providers[name], exports = self.cache[key]
            definitions.update(exports)
        pending = required - definitions
        name_only = {s for s in pending if "@" in s and s.partition("@")[0] in definitions}
        return {"elf_bits": width, "direct_dependencies": providers, "required_symbols": len(required),
                "unresolved": sorted(pending - name_only), "name_only": sorted(name_only),
                "hw_directory_candidates": [p for p in providers.values() if p and "/lib64/hw/" in p],
                "missing_libraries": [n for n, p in providers.items() if not p],
                "runtime_link_verified": False}


def inspect_composer(fs, sources, services) -> dict:
    """Keep name-only matches visible even if S1154 also uses unversioned exports."""
    from vrx_sources import BOARD, PRO

    path = "/bin/hw/vendor.qti.hardware.display.composer-service"
    binary = fs.read("", "vendor", path)
    if binary != sources.read(BOARD, "vendor", path):
        raise ValueError("Re-evaluate display ABI for the new service")
    owners = {}
    board, _ = symbols(binary, version_sources=owners)
    pro, _ = symbols(sources.read(PRO, "vendor", path))
    sf, _ = symbols(fs.read("", "system", "/system/bin/surfaceflinger"))

    def versions(names, suffix):
        return sorted({v.replace("_", ".") for name in names
                       for v in re.findall(r"composer4V(\d_\d)" + suffix, name)})

    service = services["/vendor" + path]
    exports, groups = {}, {}
    for qualified in service["name_only"]:
        name = qualified.partition("@")[0]
        lib = owners[qualified]
        target = service["direct_dependencies"][lib]
        if target != "/system/lib64/" + lib:
            raise ValueError("Review composer symbol provider: " + lib)
        if lib not in exports:
            exports[lib] = (symbols(sources.read(BOARD, "system", target))[1],
                            symbols(fs.read("", "system", target))[1])
            groups[lib] = {"same_unversioned": [], "differences": []}
        original, installed = exports[lib]
        same = name in original and name in installed and qualified not in original and qualified not in installed
        groups[lib]["same_unversioned" if same else "differences"].append(qualified)
    return {"vrx_qti_registration_imports": versions(board, "12IQtiComposer17registerAsService"),
            "pro_qti_registration_imports": versions(pro, "12IQtiComposer17registerAsService"),
            "surfaceflinger_getters": versions(sf, "9IComposer10getService"),
            "surfaceflinger_casts": versions(sf, "9IComposer8castFrom"),
            "surfaceflinger_qti_imports": sorted(name for name in sf if "IQtiComposer" in name),
            "compare_name_only": groups, "actual_service_registered": False, "runtime_link_verified": False}


def inspect_services(fs, imports):
    """Direct dependency candidates only, including the Pro framework and S1154 HALs."""
    services = {}
    for path in ("/system/bin/surfaceflinger", "/vendor/bin/hw/vendor.qti.hardware.display.composer-service",
                 "/vendor/bin/hw/android.hardware.health@2.1-service",
                 "/vendor/bin/hw/vendor.shadowcreator.hardware.nordic@1.0-service",
                 "/system/bin/app_process32", "/system/bin/app_process64",
                 "/vendor/bin/qvrservicetest", "/vendor/bin/hw/qvrservice", "/vendor/lib64/libqvrservice.so",
                 "/vendor/lib64/libqvrservice_client.qti.so", "/vendor/lib64/libqvrcamera_client.qti.so",
                 "/vendor/bin/vrx-nordic-observe"):
        board = path.startswith("/vendor/")
        data = fs.read("", "vendor" if board else "system", path.removeprefix("/vendor"))
        services[path] = imports.inspect(data, vendor=board)
    return services
