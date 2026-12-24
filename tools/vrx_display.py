"""Check the VRX composer contract against actual S1154 and Pro v74 call sites."""
from __future__ import annotations

import io
import re
import struct
import subprocess
import zipfile

from ext4 import Volume
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
from unicorn import arm64_const as arm

import stage_android_sdk as ndk
from vrx_ext4 import attrs, tree
from vrx_sensor_start import called_import, imports
from vrx_sources import BOARD, PRO

PACKAGE = "vendor.qti.hardware.display.composer"
SERVICE = "/bin/hw/" + PACKAGE + "-service"
TRANSPORT = "/lib64/" + PACKAGE + "@2.1.so"
FLINGER = "/system/bin/surfaceflinger"
QTI = "_ZN6vendor3qti8hardware7display8composer4V"
ANDROID = "_ZN7android8hardware8graphics8composer4V"
BASE = 0x1000000
SCRATCH = 0x2000000


def relocations(data: bytes) -> dict[int, str]:
    """The S1154 transport uses Android packed relocations as well as ELF RELA."""
    tool = ndk.SDK / ndk.LLVM / "bin/llvm-readelf.exe"
    lines = subprocess.check_output([tool, "-rW", "-"], input=data, timeout=30).decode("ascii")
    return {int(m[1], 16): m[2] for m in re.finditer(
        r"(?m)^([\da-f]+)\s+[\da-f]+ R_AARCH64_(?:GLOB_DAT|ABS64|RELATIVE)\s+"
        r"(?:[\da-f]{16} )?(\S+)", lines)}


def machine(image: bytes) -> Uc:
    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    vm.mem_map(BASE, (len(image) + 4095) & ~4095)
    vm.mem_write(BASE, image)
    vm.mem_map(SCRATCH, 0x10000)
    vm.reg_write(arm.UC_ARM64_REG_SP, SCRATCH + 0x8000)
    vm.reg_write(arm.UC_ARM64_REG_TPIDR_EL0, SCRATCH)
    return vm


def provider(service: bytes, transport: bytes) -> dict:
    """Follow interfaceChain's descriptor loads, stopping before HIDL string construction."""
    table = relocations(transport)
    tags = {}
    vm = machine(transport)
    for slot, name in table.items():
        if not name.endswith("10descriptorE"):
            continue
        if name.startswith(QTI) and "12IQtiComposer10" in name:
            label = "IQtiComposer@" + name[len(QTI):][:3].replace("_", ".")
        elif name.startswith(ANDROID) and "9IComposer10" in name:
            label = "IComposer@" + name[len(ANDROID):][:3].replace("_", ".")
        elif name == "_ZN7android4hidl4base4V1_05IBase10descriptorE":
            label = "IBase@1.0"
        else:
            continue
        addr = SCRATCH + 0x100 + len(tags) * 8
        tags[addr] = label
        vm.mem_write(BASE + slot, struct.pack("<Q", addr))
        vm.mem_write(addr, struct.pack("<Q", addr))

    # Execute the six loads as written by the original compiler. Skip
    # only the String(char const*) calls. No descriptor is synthesized.
    chain = []
    calls = dict(imports(transport))
    start = 0x27118
    for call in range(0x27158, 0x271c0, 20):
        if "11hidl_stringC" not in called_import(transport, calls, call):
            raise ValueError("Unexpected S1154 descriptor constructor")
        vm.emu_start(BASE + start, BASE + call, count=32)
        if vm.reg_read(arm.UC_ARM64_REG_PC) != BASE + call:
            raise ValueError("Incomplete S1154 interface chain")
        chain.append(tags[vm.reg_read(arm.UC_ARM64_REG_X1)])
        start = call + 4
    vm.emu_start(BASE + start, BASE + 0x271cc, count=4)
    if vm.reg_read(arm.UC_ARM64_REG_W2) != len(chain) or chain != [
        "IQtiComposer@2.1", "IQtiComposer@2.0", "IComposer@2.3",
        "IComposer@2.2", "IComposer@2.1", "IBase@1.0",
    ]:
        raise ValueError("Changed QTI composer inheritance")

    def find(rows, prefix):
        slot, = [addr for addr, name in rows.items() if name.startswith(prefix)]
        return slot

    # The first virtual method is isRemote(), immediately before interfaceChain.
    proxy = QTI + "2_115BpHwQtiComposer"
    origin = find(table, proxy + "14interfaceChain") - 8
    service_table = relocations(service)
    server = find(service_table, QTI + "2_112IQtiComposer14interfaceChain") - 8
    slots = {}
    for method, expected in (("12createClient", 0x78), ("16createClient_2_3", 0x80)):
        slot = find(table, proxy + method) - origin
        if slot != expected or service_table[server + slot] != "3147c":
            raise ValueError("VRX composer client factory changed")
        slots[hex(slot)] = method[2:]
    return {"interface_chain": chain, "client_methods": slots, "service_client_entry": "0x3147c"}


def instance_names(service: bytes, sf: bytes) -> dict:
    """Read both actual libc++ arguments before registerAsService and GetProperty."""
    def short(vm, reg):
        buf = bytes(vm.mem_read(vm.reg_read(reg), 24))
        if buf[0] & 1 or buf[0] > 44:
            raise ValueError("Unexpected composer instance string")
        return buf[1:1 + buf[0] // 2].decode("ascii")

    if not called_import(service, dict(imports(service)), 0x478a4).startswith(
            QTI + "2_112IQtiComposer17registerAsService"):
        raise ValueError("Unexpected VRX service registration")
    vm = machine(service)
    vm.reg_write(arm.UC_ARM64_REG_X29, SCRATCH + 0x8100)
    vm.emu_start(BASE + 0x47870, BASE + 0x478a4, count=20)
    registered = short(vm, arm.UC_ARM64_REG_X1)
    if not called_import(sf, dict(imports(sf)), 0x1804a4).startswith("_ZN7android4base11GetProperty"):
        raise ValueError("Unexpected SurfaceFlinger property lookup")
    vm = machine(sf)
    vm.reg_write(arm.UC_ARM64_REG_X0, SCRATCH + 0x4000)
    vm.emu_start(BASE + 0x18043c, BASE + 0x1804a4, count=32)
    key = bytes(vm.mem_read(SCRATCH + 0x4000, 26)).rstrip(b"\0").decode("ascii")
    default = short(vm, arm.UC_ARM64_REG_X1)
    if key != "debug.sf.hwc_service_name" or registered != default or default != "default":
        raise ValueError("Composer service names differ")
    return {"property": key, "lookup_default": default, "registration_argument": registered}


def negotiate(image: bytes, offered: list[str]) -> dict:
    """Execute Pro's getService and cast selection up to, but not through, createClient."""
    vm = machine(image)
    # Return a tagged object only for service versions in the supplied chain.
    # The rest of the selection, including which virtual slot to call, is stock.
    obj = SCRATCH + 0x1000
    vtable = SCRATCH + 0x2000
    vm.mem_write(obj, struct.pack("<Q", vtable))
    for offset in (0x78, 0x80, 0x88):
        vm.mem_write(vtable + offset, struct.pack("<Q", SCRATCH + 0x3000 + offset))
    vm.reg_write(arm.UC_ARM64_REG_X29, SCRATCH + 0x8100)
    vm.reg_write(arm.UC_ARM64_REG_X19, SCRATCH + 0x4000)
    vm.reg_write(arm.UC_ARM64_REG_X21, SCRATCH + 0x4008)
    calls = dict(imports(image))
    requests = []
    boundary = {0x11cde4, 0x11ceb8, 0x11cf9c}

    def follow(cpu, pc, size, context):
        address = pc - BASE
        if address in boundary:
            cpu.emu_stop()
            return
        insn, = struct.unpack_from("<I", image, address)
        if insn >> 26 != 0x25:  # BL
            return
        name = called_import(image, calls, address)
        if name.startswith(ANDROID):
            version = name[len(ANDROID):][:3].replace("_", ".")
            method = "10getService" if not requests else "8castFrom"
            if "9IComposer" + method not in name:
                raise ValueError("Unexpected composer lookup")
            out = cpu.reg_read(arm.UC_ARM64_REG_X8)
            if requests:
                service = cpu.reg_read(arm.UC_ARM64_REG_X0)
                if cpu.mem_read(service, 8) != struct.pack("<Q", obj):
                    raise ValueError("Wrong composer cast source")
                out += 40  # Return<sp<IComposer>> after return_status
            requests.append(version)
            cpu.mem_write(out, struct.pack("<Q", obj if "IComposer@" + version in offered else 0))
        elif name not in ("_ZNK7android8hardware7details13return_status16onValueRetrievalEv",
                          "_ZN7android8hardware7details13return_statusD2Ev",
                          "_ZNK7android7RefBase9incStrongEPKv", "_ZNK7android7RefBase9decStrongEPKv"):
            raise ValueError("Unexpected SurfaceFlinger call: " + name)
        cpu.reg_write(arm.UC_ARM64_REG_PC, pc + 4)

    vm.hook_add(UC_HOOK_CODE, follow)
    vm.emu_start(BASE + 0x11cce8, BASE + 0x11cfa0, count=160)
    pc = vm.reg_read(arm.UC_ARM64_REG_PC) - BASE
    if pc not in boundary:
        raise ValueError("Incomplete SurfaceFlinger negotiation")
    slot = None
    if pc != 0x11cf9c:
        if vm.reg_read(arm.UC_ARM64_REG_X0) != obj:
            raise ValueError("Invalid composer receiver")
        slot = hex(vm.reg_read(arm.UC_ARM64_REG_X9) - SCRATCH - 0x3000)
    return {"lookups": requests, "slot": slot, "end": hex(pc)}


def exercise(service: bytes, transport: bytes, surfaceflinger: bytes) -> dict:
    result = provider(service, transport)
    vrx = result["interface_chain"]
    cases = {}
    for label, offered, order, slot in (
        ("vrx", vrx, ["2.1", "2.4", "2.3"], "0x80"),
        ("with_2_4", vrx + ["IComposer@2.4"], ["2.1", "2.4"], "0x88"),
        ("only_2_1", ["IComposer@2.1"], ["2.1", "2.4", "2.3"], "0x78"),
        ("no_service", [], ["2.1"], None),
    ):
        trace = negotiate(surfaceflinger, offered)
        if trace["lookups"] != order or trace["slot"] != slot:
            raise ValueError("Invalid SurfaceFlinger composer selection: " + label)
        cases[label] = trace
    return {**result, "instances": instance_names(service, surfaceflinger), "surfaceflinger": cases, "selected": result["client_methods"][cases["vrx"]["slot"]],
            "simulated_lookup": True, "binder_called": False, "client_created": False,
            "present_verified": False}


def period_sources(sf: bytes, hal: bytes) -> dict:
    """Exercise both Pro period selectors with tagged query and stored-mode values."""
    # The 2.4 server dispatch and the SurfaceFlinger wrapper must agree.
    if (b"18BnHwComposerClient27_hidl_getDisplayVsyncPeriod" not in hal or
            struct.unpack_from("<I", hal, 0x48a3c)[0] != 0xf9410e69 or
            struct.unpack_from("<I", sf, 0x12382c)[0] != 0xf9410d09):
        raise ValueError("Review getDisplayVsyncPeriod dispatch")
    vm = machine(sf)
    client, display, mode = SCRATCH + 0x1000, SCRATCH + 0x2000, SCRATCH + 0x3000
    stack = vm.reg_read(arm.UC_ARM64_REG_SP)

    def run(start, stop):
        vm.emu_start(BASE + start, BASE + stop, count=40)
        if vm.reg_read(arm.UC_ARM64_REG_PC) != BASE + stop:
            raise ValueError("Unexpected Pro period path at " + hex(start))

    # Missing 2.4 client on the display. The original guard returns -38
    # before calling through the unsupported 2.4 virtual method.
    vm.reg_write(arm.UC_ARM64_REG_X12, client)
    run(0x1346d8, 0x134658)
    run(0x134670, 0x134674)
    missing = vm.reg_read(arm.UC_ARM64_REG_W0) - 2**32
    if missing != -38:
        raise ValueError("Unknown missing-client status")

    # Confirm the independent inner wrapper guard and its dispatch slot.
    vm.reg_write(arm.UC_ARM64_REG_X0, client)
    run(0x1237f8, 0x123864)
    if vm.reg_read(arm.UC_ARM64_REG_W0) != 8:
        raise ValueError("Unexpected 2.4 wrapper null result")
    vm.mem_write(client + 0x28, struct.pack("<Q", client + 0x100))
    vm.mem_write(client + 0x100, struct.pack("<Q", client + 0x200))
    vm.mem_write(client + 0x418, struct.pack("<Q", client + 0x500))
    vm.reg_write(arm.UC_ARM64_REG_X0, client)
    run(0x1237f8, 0x123838)
    if vm.reg_read(arm.UC_ARM64_REG_X9) != client + 0x500:
        raise ValueError("Unexpected period method")

    vm.mem_write(display + 0xa8, struct.pack("<Q", mode))
    paths = {}
    for call, current, output, result, stop in (
        (0x11b34c, arm.UC_ARM64_REG_X19, arm.UC_ARM64_REG_X20, arm.UC_ARM64_REG_X0, 0x11b368),
        (0x11b41c, arm.UC_ARM64_REG_X20, arm.UC_ARM64_REG_X21, arm.UC_ARM64_REG_X8, 0x11b438),
    ):
        if struct.unpack_from("<I", sf, call)[0] != (0x94000000 | ((0x134518 - call) // 4)):
            raise ValueError("Period caller changed")
        selected = []
        for status, direct, cached in ((0, 101, 203), (missing, 0, 307), (missing, 0, 409)):
            vm.mem_write(stack, struct.pack("<Q", direct))
            vm.mem_write(mode + 0x20, struct.pack("<Q", cached))
            vm.reg_write(current, display)
            vm.reg_write(output, stack)
            vm.reg_write(arm.UC_ARM64_REG_W0, status & 0xffffffff)
            run(call + 4, stop)
            selected.append(vm.reg_read(result))
        if selected != [101, 307, 409]:
            raise ValueError("Unexpected period selection")
        paths[hex(call)] = selected
    return {"method_offset": "0x218", "no_v24_status": missing, "selector_tags": paths,
            "no_v24_source": "display[0xa8]->field[0x20]", "period_measured": False,
            "mode_change_verified": False}


def strata_selection(binary: bytes) -> dict:
    """Execute the installed 64-bit XR isStrataEnabled predicate up to cleanup."""
    calls = dict(imports(binary))
    if ("11GetProperty" not in called_import(binary, calls, 0xca44) or
            "7compareEmmPKcm" not in called_import(binary, calls, 0xca7c)):
        raise ValueError("Unknown XR service selection")
    results = {}
    for value in (b"", b"default", b"display"):
        vm = machine(binary)
        vm.reg_write(arm.UC_ARM64_REG_X29, SCRATCH + 0x8060)
        vm.reg_write(arm.UC_ARM64_REG_X0, SCRATCH + 0x4000)
        vm.emu_start(BASE + 0xca04, BASE + 0xca44, count=24)
        key = bytes(vm.mem_read(SCRATCH + 0x4000, 24))
        if (key != b"ro.ovr.hwc_service_name\0" or
                vm.mem_read(vm.reg_read(arm.UC_ARM64_REG_X1), 24) != bytes(24)):
            raise ValueError("Unexpected default XR composer property")
        result = vm.reg_read(arm.UC_ARM64_REG_X8)
        vm.mem_write(result, bytes([2 * len(value)]) + value + b"\0")
        vm.hook_add(UC_HOOK_CODE, lambda cpu, *_: cpu.emu_stop(), begin=BASE + 0xcab0, end=BASE + 0xcab0)
        vm.emu_start(BASE + 0xca48, BASE + 0xca7c, count=20)
        if vm.reg_read(arm.UC_ARM64_REG_PC) == BASE + 0xca7c:
            if (vm.reg_read(arm.UC_ARM64_REG_X0) != result or vm.reg_read(arm.UC_ARM64_REG_X1) or
                    vm.reg_read(arm.UC_ARM64_REG_X2) != 2**64 - 1):
                raise ValueError("Unexpected XR service comparison")
            length = vm.reg_read(arm.UC_ARM64_REG_X4)
            if length != 7:
                raise ValueError("Unexpected Strata service name length")
            literal = vm.mem_read(vm.reg_read(arm.UC_ARM64_REG_X3), length)
            vm.reg_write(arm.UC_ARM64_REG_W0, int(value != literal))
            vm.emu_start(BASE + 0xca80, BASE + 0xcab0, count=10)
        if vm.reg_read(arm.UC_ARM64_REG_PC) != BASE + 0xcab0:
            raise ValueError("Incomplete Strata check")
        results[value.decode() or "unset"] = bool(vm.reg_read(arm.UC_ARM64_REG_W19))
    if results != {"unset": False, "default": False, "display": True}:
        raise ValueError("Unexpected Quest XR composer selection")
    return results


def scan_consumers(fs) -> dict:
    """Scan installed code, including the payloads Android actually mounts."""
    counts = {"ELF": 0, "DEX": 0, "precompiled": 0, "packages": 0, "apex": 0, "init": 0}
    references = []
    package = PACKAGE.encode()
    markers = (b"IQtiComposer", package, package.replace(b".", b"/"))
    expected = {"/vendor" + SERVICE}
    for directory, versions in (("lib", ("1.0", "2.0")), ("lib64", ("1.0", "2.0", "2.1"))):
        expected.update(f"/vendor/{directory}/{PACKAGE}@{v}.so" for v in versions)

    def check(path, data, kind):
        counts[kind] += 1
        if any(key in data for key in markers):
            references.append(path)
        if kind == "init" and path != "/vendor" + RC and re.search(
                rb"(?m)^\s*(?:service\s+(?:vendor\.oculus\.hardware\.composer-service|vendor\.qti\.hardware\.display\.composer)\s|"
                rb"interface\s+\S+::I(?:Qti)?Composer\s+default\s*$)", data):
            raise ValueError("Competing composer service in " + path)
        if kind == "init" and re.search(rb"(?m)^\s*(?:setprop\s+)?(?:debug\.sf|ro\.ovr)\.hwc_service_name[=\s]", data):
            raise ValueError("Review SurfaceFlinger service override: " + path)

    def scan(prefix, volume):
        for member, inode in tree(volume):
            if inode.i_mode.value >> 12 != 8:
                continue
            path = prefix + member
            with inode.open() as stream:
                magic = stream.read(4)
                if magic == b"\x7fELF":
                    check(path, magic + stream.read(), "ELF")
                elif member.endswith((".apex", ".capex")):
                    with zipfile.ZipFile(io.BytesIO(magic + stream.read())) as apex:
                        if "original_apex" in apex.namelist():
                            with zipfile.ZipFile(io.BytesIO(apex.read("original_apex"))) as nested:
                                payload = nested.read("apex_payload.img")
                        else:
                            payload = apex.read("apex_payload.img")
                    counts["apex"] += 1
                    with io.BufferedReader(io.BytesIO(payload)) as image:
                        del payload
                        scan(path + "!", Volume(image))
                elif member.endswith((".jar", ".apk", ".zip")) and magic.startswith(b"PK"):
                    with zipfile.ZipFile(io.BytesIO(magic + stream.read())) as archive:
                        counts["packages"] += 1
                        for item in archive.infolist():
                            for suffix, kind in ((".dex", "DEX"), (".so", "ELF"),
                                                 (".vdex", "precompiled"), (".odex", "precompiled")):
                                if item.filename.endswith(suffix):
                                    check(path + "!" + item.filename, archive.read(item), kind)
                                    break
                elif member.endswith((".odex", ".oat", ".art", ".vdex", ".dex")):
                    check(path, magic + stream.read(), "DEX" if member.endswith(".dex") else "precompiled")
                elif member.endswith((".prop", ".rc")):
                    check(path, magic + stream.read(), "init")

    for part in ("system", "system_ext", "product", "vendor", "odm"):
        scan("" if part == "system" else "/" + part, fs.volume("", part))
    scripts = {"/vendor/etc/init/vendor.qti.hardware.display.composer-service.rc",
               "/vendor/etc/init/feature_enabler_client.rc"}
    if set(references) != expected | scripts:
        raise ValueError("Review private composer users: " + str(sorted(set(references) ^ (expected | scripts))))
    return {"checked": counts, "private_references": sorted(references),
            "dynamic_lookup_verified": False, "scope": "code and init literal references"}


RC = "/etc/init/" + PACKAGE + "-service.rc"
CONTEXTS = {
    "file": [
        (rb"/(odm|vendor/odm|vendor)/lib(64)?/hw/vendor\.oculus\.hardware\.graphics\.composer@1\.([0-9])+-impl(-[A-Za-z0-9_]+)?\.so",
         b"same_process_hal_file"),
        (rb"/(odm|vendor/odm|vendor)/lib(64)?/vendor\.oculus\.hardware\.graphics\.composer@1\.([0-9])+\.so",
         b"same_process_hal_file"),
        (rb"/(vendor|system/vendor)/lib(64)?/libdisplayconfig\.qti\.so",
         b"same_process_hal_file"),
        (rb"/(vendor|system/vendor)/lib(64)?/vendor\.display\.config@([0-9])\.([0-9])+\.so",
         b"same_process_hal_file"),
    ],
    "hwservice": [
        (b"vendor.oculus.hardware.graphics.composer::IComposer",
         b"hal_oculus_display_hwservice"),
    ],
}


def service_config(sources, chain: list[str]) -> bytes:
    """Advertise exactly the original service chain to init for interface start requests."""
    raw = sources.read(BOARD, "vendor", RC)
    head, tail = raw.split(b"\n", 1)
    if (head != f"service {PACKAGE} /vendor{SERVICE}".encode() or
            not tail.startswith(b"    class hal animation\n") or
            re.search(rb"(?m)^\s*(interface|disabled|override|oneshot|service)\b", tail)):
        raise ValueError("Unexpected VRX composer init service")
    aliases = {"IQtiComposer": PACKAGE, "IComposer": "android.hardware.graphics.composer"}
    lines = []
    for label in chain:
        if label == "IBase@1.0":
            continue
        interface, version = label.split("@")
        lines.append(f"    interface {aliases[interface]}@{version}::{interface} default\n")
    return head + b"\n" + "".join(lines).encode("ascii") + tail


def startup_chain(fs) -> dict:
    """Check the installed init dependency order and reject Pro-only SyncBoss waits."""
    flinger = fs.read("", "system", "/system/etc/init/surfaceflinger.rc")
    composer = fs.read("", "vendor", RC)
    allocator = fs.read(
        "", "vendor", "/etc/init/vendor.qti.hardware.display.allocator-service.rc")
    init = fs.read("", "system", "/system/etc/init/hw/init.rc")
    for label, data, classes, restart in (
        ("surfaceflinger", flinger, b"    class core animation\n", b"    onrestart restart zygote\n"),
        ("composer", composer, b"    class hal animation\n", b"    onrestart restart surfaceflinger\n"),
        ("allocator", allocator, b"    class hal animation\n", b"    onrestart restart surfaceflinger\n"),
    ):
        if classes not in data or restart not in data or re.search(
                rb"(?m)^\s*(?:disabled|oneshot)\b", data):
            raise ValueError("Invalid display startup service: " + label)
    hal = [match.start() for match in re.finditer(rb"(?m)^    class_start hal\n", init)]
    core = [match.start() for match in re.finditer(rb"(?m)^    class_start core\n", init)]
    if len(hal) != 1 or len(core) != 1 or hal[0] >= core[0]:
        raise ValueError("Display HAL does not start before SurfaceFlinger")
    syncboss = []
    for part in ("system", "system_ext", "product", "vendor", "odm"):
        for path, inode in tree(fs.volume("", part)):
            if not path.endswith(".rc") or inode.i_mode.value >> 12 != 8:
                continue
            with inode.open() as stream:
                for number, raw in enumerate(stream.read().splitlines(), 1):
                    line = raw.split(b"#", 1)[0]
                    if b"vendor.syncbosshal.fw_update_complete" in line:
                        syncboss.append(f"{part}{path}:{number}")
    if syncboss:
        raise ValueError("Pro SyncBoss wait remains in " + ", ".join(syncboss))
    return {
        "surfaceflinger": {"class": ["core", "animation"], "onrestart": "zygote"},
        "composer": {"class": ["hal", "animation"], "onrestart": "surfaceflinger"},
        "allocator": {"class": ["hal", "animation"], "onrestart": "surfaceflinger"},
        "hal_before_core": True,
        "syncboss_wait_sources": syncboss,
        "runtime_start_order_verified": False,
    }


def install(fs, sources) -> dict:
    ndk.verify_local()
    result = exercise(sources.read(BOARD, "vendor", SERVICE), sources.read(BOARD, "vendor", TRANSPORT),
                      sources.read(PRO, "system", FLINGER))
    fs.write(RC, service_config(sources, result["interface_chain"]))
    relabeled = []
    label = b"u:object_r:same_process_hal_file:s0\0"
    for path in (
        "/lib64/libdisplayconfig.qti.so",
        "/lib64/vendor.display.config@2.0.so",
        "/lib/libdisplayconfig.qti.so",
        "/lib/vendor.display.config@2.0.so",
    ):
        try:
            inode = fs.volume.inode_at(path)
        except FileNotFoundError:
            continue
        metadata = list(attrs(inode))
        if metadata[3] != label:
            metadata[3] = label
            fs.replace(path, fs.original(path), tuple(metadata))
            relabeled.append(path)
    result["runtime_relabeled"] = relabeled
    return result


def inspect(fs, sources) -> dict:
    def original(model, part, path):
        binary = fs.read("", part, path)
        if binary != sources.read(model, part, path):
            raise ValueError("Composer ABI changed: " + path)
        return binary

    ndk.verify_local()
    selection = exercise(original(BOARD, "vendor", SERVICE), original(BOARD, "vendor", TRANSPORT),
                         original(PRO, "system", FLINGER))
    if fs.read("", "vendor", RC) != service_config(sources, selection["interface_chain"]):
        raise ValueError("Unexpected VRX composer init bindings")
    strata = strata_selection(original(PRO, "system_ext", "/lib64/libosndk.lazy.so"))
    return {**selection, "strata_enabled_64": strata, "startup": startup_chain(fs),
            **scan_consumers(fs)}
