"""Exercise v74's candidate conversion, scan filters and address handoff without radio access."""
from __future__ import annotations

import struct


def stock_pair_requests(sources) -> tuple[bytes, dict]:
    """Recover foreground arguments, then run the v74 RemoteService constructor.

    No UI, Binder permissions or live device are simulated here. The final
    handoff uses plain values so no pointer from a stock process is reused.
    """
    import io
    import zipfile
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_X29, UC_ARM64_REG_PC, UC_ARM64_REG_SP
    from vrx_sources import PRO, Q2

    def dex(system, path):
        with zipfile.ZipFile(io.BytesIO(sources.read(system, "system_ext", path))) as archive:
            return archive.read("classes.dex")

    def string(data, index):
        table, = struct.unpack_from("<I", data, 60)
        pos, = struct.unpack_from("<I", data, table + 4*index)
        # Both names are short ASCII constants with single-byte lengths.
        return data[pos+1:pos+1+data[pos]]

    def nux(system, suffix):
        name = "FirstTimeNux" + suffix
        d = dex(system, f"/app/{name}/{name}.apk")
        init, call = 0xc9d68, 0x1090c2
        # ControllerModule.<clinit>: SECONDS.toMillis -> static A04.
        # A00 selects a const/4 in v1, loads A04 into v0 and calls (v2,v1,v0).
        if (not d.startswith(bytes.fromhex("6202441f16003c006e30843e02010b0184106700be1d0e00"), init) or
                not d.startswith(bytes.fromhex("1a00003a6e20873c06000a00380004001201280b1a00aa3b"
                                               "6e20873c06000a0012213800030012116000be1d6e30f53a1200"), call) or
                (string(d, 0x3a00), string(d, 0x3baa)) != (b"primary", b"secondary")):
            raise ValueError("Review v74 controller setup on " + suffix)
        return [d[call+i] >> 4 for i in (17, 39, 33)], struct.unpack_from("<h", d, init+6)[0]*1000

    slots, timeout = nux(PRO, "Seacliff")
    if (slots, timeout) != nux(Q2, "Hollywood") or slots != [0, 1, 2]:
        raise ValueError("Review first-time pairing slots")
    platform = dex(PRO, "/framework/com.oculus.os.platform.jar")
    if not platform.startswith(bytes.fromhex("12006e10c10503000a0138010d00543197027230fd1941050a04"), 0x37240):
        raise ValueError("Review Controllers.scanAndPairDevice argument order")
    companion = dex(PRO, "/priv-app/CompanionServer/CompanionServer.apk")
    if (not companion.startswith(bytes.fromhex("1301983a01402202df1270100f9302005920232c71205a64"), 0x23d62e)
            or not companion.startswith(bytes.fromhex("6e10df6f01000a03380307006e10db6f01000a0328031303983a"),
                                        0x23d71c)):
        raise ValueError("Review CompanionServer pairing defaults")
    default, = struct.unpack_from("<h", companion, 0x23d734)
    remote = sources.read(PRO, "system_ext", "/lib64/libremoteservice.so")
    if remote != sources.read(Q2, "system_ext", "/lib64/libremoteservice.so"):
        raise ValueError("Review RemoteService v74 scan ABI")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x10000, 0x2000)
    cpu.mem_write(0x10000, remote[0x10000:0x12000])
    cpu.mem_map(0x21000, 0x2000)
    stack, glue, table = 0x22000, 0x22100, 0x22200
    cpu.mem_write(glue, struct.pack("<Q", table))
    cpu.mem_write(table+0x68, struct.pack("<Q", 0x123456))
    cpu.reg_write(UC_ARM64_REG_SP, stack)

    cpu.reg_write(UC_ARM64_REG_X29, stack+0x40)

    def execute(pc, end, **registers):
        for key, value in registers.items():
            cpu.reg_write(UC_ARM64_REG_X0+int(key[1:]), value)
        cpu.emu_start(pc, end, count=32)
        if cpu.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError(f"Unexpected RemoteService dispatch at {pc:#x}")

    def request(slot, ms):
        # Run scanAndPairDevice up to the filtered call. Also verify the
        # final virtual dispatch after the stock validity and busy checks.
        cpu.mem_write(stack, bytes([0xff])*64)
        execute(0x10ecc, 0x10f0c, x1=slot, x2=ms)
        execute(0x10b5c, 0x10b70, x21=stack, x25=glue, x26=ms)
        if [cpu.reg_read(UC_ARM64_REG_X0+i) for i in (0, 1, 2, 8)] != [glue, stack, ms, 0x123456]:
            raise ValueError("Unexpected v74 scan argument order")
        hand, address, serial, model = struct.unpack("<i4xq24si", cpu.mem_read(stack+8, 44))
        if (hand, address, serial, model) != (slot, -1, bytes(24), -1):
            raise ValueError("Unexpected first-time filter")
        return struct.pack("<iiqQq", hand, model, address, 0, ms)

    samples = b"".join(request(slot, timeout) for slot in slots)
    # Companion uses the filtered transaction directly. Exercise its default
    # duration with a left-side request without any optional restrictions.
    samples += struct.pack("<iiqQq", 1, -1, -1, 0, default)
    return samples, {"nux_slots": slots, "nux_timeout_ms": timeout, "companion_default_ms": default,
                     "remote_dispatch_slot": 0x68, "live_frontend": False}


def inspect_pair_filter(sources, receipts: list[bytes]) -> dict:
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_X29, UC_ARM64_REG_PC, UC_ARM64_REG_SP
    from vrx_sensor_start import called_import, imports
    from vrx_sources import PRO, Q2

    def original(name):
        path = "/lib64/" + name + ".so"
        data = sources.read(PRO, "system_ext", path)
        if data != sources.read(Q2, "system_ext", path):
            raise ValueError("Review v74 pairing for " + name)
        return data

    wrapper = original("libvrsensors-hidlwrapper")
    cms = original("libcmsservice-headset")
    if (len(receipts) != 2 or any(len(record) != 48 for record in receipts) or
            struct.unpack_from("<Q", wrapper, 0xba070)[0] != 0x8dae0 or
            struct.unpack_from("<Q", wrapper, 0xb9268+0x28)[0] != 0x6bbe4 or
            called_import(wrapper, dict(imports(wrapper)), 0x8dbb0) != "strncpy"):
        raise ValueError("Unexpected controller management callback")
    radio = sources.read(Q2, "odm", "/lib64/libsyncboss.so")
    service = sources.read(Q2, "odm", "/bin/hw/vendor.oculus.hardware.sensors@1.0-service")
    symbols = dict(imports(service))
    for call, method in ((0x9e97c, "enumerate_advertising_devices"), (0x9ee44, "pair"), (0x9fe64, "unpair")):
        if called_import(service, symbols, call) != "syncboss_input_" + method:
            raise ValueError("Review v74 management dispatch")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    for data, start, size in ((wrapper, 0x8d000, 4096), (wrapper, 0x6b000, 4096),
                              (cms, 0xa8000, 12288), (radio, 0x53000, 4096),
                              (service, 0x9e000, 8192)):
        cpu.mem_map(start, size)
        cpu.mem_write(start, data[start:start+size])
    cpu.mem_map(0x10000, 0x4000)
    wire, candidate, request, criteria, stack = 0x10000, 0x10100, 0x10200, 0x10300, 0x12000
    client, table = 0x10400, 0x10500
    cpu.reg_write(UC_ARM64_REG_SP, stack)
    cpu.reg_write(UC_ARM64_REG_X29, stack+0x100)
    cpu.mem_write(client, struct.pack("<Q", table))
    cpu.mem_write(table+0x88, struct.pack("<Q", 0x123456))

    def reg(n):
        return cpu.reg_read(UC_ARM64_REG_X0+n)

    def run(start, end, **regs):
        for key, value in regs.items():
            cpu.reg_write(UC_ARM64_REG_X0+int(key[1:]), value)
        cpu.emu_start(start, end, count=64)
        if cpu.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError(f"Unexpected pairing path at {start:#x}")

    # ControllerGlue takes ownership of the management object *before*
    # timing its scan. Check both ownership branches and the zero-result
    # back edge against the ARM64 code shipped on both headsets.
    imports_cms = dict(imports(cms))
    for site in (0xa892c, 0xa89a8):
        if called_import(cms, imports_cms, site) != "_ZNSt3__16chrono12steady_clock3nowEv":
            raise ValueError("Review CMS scan time base")
    cpu.mem_write(table+0x60, struct.pack("<Q", 0x11000))
    cpu.mem_write(table+0x10, struct.pack("<Q", 0x11100))
    for dispatch in (0xa88fc, 0xa8ed8):
        run(dispatch, dispatch+12, x0=client)
        if reg(9) != 0x11000 or reg(8) != stack+0x70:
            raise ValueError("Review CMS management client getter")
        cpu.mem_write(reg(8), struct.pack("<Q", client))
        run(0xa8918 if dispatch == 0xa88fc else 0xa8ee8, 0xa892c)
        if reg(26) != client or reg(20) != 1_000_000:
            raise ValueError("Review CMS management ownership or timeout scale")
    for duration in (15_000, 60_000):
        run(0xa8968, 0xa896c, x20=1_000_000, x22=duration)
        limit = duration * 1_000_000
        if reg(22) != limit:
            raise ValueError("Unexpected CMS time unit")
        cpu.mem_write(stack+0x40, struct.pack("<Q", 1_000))
        run(0xa89ac, 0xa89d4, x0=1_000+limit)
        if reg(0) != client or reg(9) != 0x11100 or reg(8) != stack+0x100-0xd8:
            raise ValueError("Review CMS getAdvertisingControllers call")
        # Empty vector constructed by the original caller. No sleep or
        # service lookup on this branch before checking steady_clock again.
        run(0xa89d8, 0xa89a8)
        run(0xa89ac, 0xa8f28, x0=1_001+limit)

    # S1154 has no Meta DM reports. Check how the stock non-DM radio
    # version maps an absent status and how the extended variant decodes it.
    packet, event = 0x10600, 0x10700
    for version in (1, 2):
        for bits in range(16):
            cpu.mem_write(packet, bytes([version]) + bytes(30) + bytes([bits]) + bytes(8) + b"X")
            cpu.mem_write(event, bytes(40))
            run(0x53db4, 0x53e14, x23=packet, x26=packet, x21=event, x25=0)
            run(0x9eb74, 0x9ebd0, x27=event+36, x22=0)
            status = bytes(cpu.mem_read(stack+0x100-0x30, 5))
            expected = bytes((bits >> i) & 1 for i in range(4)) if version == 2 else bytes(4)
            if status != expected + b"X":
                raise ValueError("Unexpected v74 DM flags or extension byte")
    for begin, result in ((0x9ef94, 0), (0x9eeec, 1), (0x9f128, 2)):
        run(begin, 0x9f12c, x19=-110)
        if reg(0) != result:
            raise ValueError("Unexpected v74 pair result")
    # Original unpair treats ENODEV as success. A missing radio is never
    # proof of removal on VRX, where we still require a fresh empty bond.
    for error, end in ((0, 0x9fe74), (-19, 0x9fe74), (-5, 0x9ff10)):
        run(0x9fe68, end, x0=error)

    def accepts(slot, key, kind=1):
        # Build the optional slot and 64-bit address from the CMS request.
        cpu.mem_write(request+8, struct.pack("<I4xQ", slot, key))
        cpu.mem_write(criteria, bytes(64))
        run(0xa8570, 0xa85d8, x0=criteria, x1=request, x19=criteria, x20=request)
        cpu.mem_write(criteria+24, struct.pack("<IB", kind, 1))
        cpu.mem_write(stack+32, struct.pack("<QQ", request+64, candidate+8))
        run(0xa8040, 0xa80e8, x19=candidate, x21=criteria)
        # Skip logging. Stop at the first rejection before any log or
        # string allocation. No serial filter or prior selection is set.
        pc = 0xa80ec
        for _ in range(32):
            if pc in (0xa81b0, 0xa81cc, 0xa8288):
                return False
            if pc == 0xa8244:
                return True
            cpu.emu_start(pc, 0xa8398, count=1)
            pc = cpu.reg_read(UC_ARM64_REG_PC)
        raise ValueError("Unexpected CMS scan decision")

    rejected = 0
    for slot, record in enumerate(receipts):
        kind, key, serial, status, flags = struct.unpack("<I4xQ16s5s3xI4x", record)
        expected = 0x020000000004 if slot == 0 else 0x020000000002
        expected_serial = b"R0123456789AB" if slot == 0 else b"L0123456789AB"
        if (kind != 1 or key != expected or serial != expected_serial.ljust(16, b"\0") or
                flags != (0x250, 0x260)[slot] or status != bytes(5)):
            raise ValueError("Invalid S1154 identity or unexpected maintenance flags")
        # Use the exact vector element read from the generated v74 server.
        data = record
        cpu.mem_write(wire, data)
        run(0x8db4c, 0x8dbb0, x21=wire+16, x20=stack+16)
        if [reg(i) for i in range(3)] != [stack+16, wire+16, 16]:
            raise ValueError("Unexpected advertising serial")
        cpu.mem_write(stack+16, serial)
        cpu.mem_write(client+32, struct.pack("<QQ", candidate, candidate+48))
        run(0x8dbb4, 0x8dbdc, x19=client+24)
        if bytes(cpu.mem_read(candidate, 48)) != data:
            raise ValueError("Unexpected advertising conversion")
        if not accepts(slot, key):
            raise ValueError("CMS rejected the receiver's own side")
        for args in ((slot ^ 1, key), (slot, key ^ 1), (slot, key ^ (1 << 48)),
                     (slot, key ^ (1 << 63)), (slot, key, 2)):
            if accepts(*args):
                raise ValueError("Unexpected match in v74 scan filter")
            rejected += 1

        # Select the normal factory JEDI path and follow the exact address
        # through ControllerGlue and HidlWrapper up to indirect calls.
        run(0xa8c00, 0xa8c3c, x27=candidate, x24=slot, x26=client)
        if (reg(1), reg(2), reg(3), reg(4)) != (slot, candidate, client, 0):
            raise ValueError("Unexpected pairDevice arguments")
        cpu.mem_write(stack+0x3c, struct.pack("<IQ", reg(4), reg(2)))
        cpu.mem_write(table+0x28, struct.pack("<Q", 0x6bbe4))
        run(0xaa000, 0xaa11c, x25=client)
        if (reg(8), reg(1)) != (0x6bbe4, key):
            raise ValueError("Unexpected pairController address")
        cpu.mem_write(stack+8, struct.pack("<Q", client))
        run(0x6bc28, 0x6bc40, x19=reg(1))
        if reg(9) != 0x123456 or bytes(cpu.mem_read(reg(1), 8)) != struct.pack("<Q", key):
            raise ValueError("Management client lost address bits")
    return {"cms_slots": [0, 1], "receiver_channels": [1, 0], "candidate_bytes": 48,
            "mismatches_rejected": rejected, "address_bits": 64, "pair_controller_slot": 0x88,
            "unverified_advertising_offsets": [36], "stock_status_cases": 32,
            "pair_results": {"success": 0, "timeout": 1, "error": 2},
            "management_getters": [0xa8908, 0xa8ee4], "stock_scan_timeout_ms": [15000, 60000],
            "empty_scan_rechecks_clock": True, "client_before_scan_timer": True,
            "radio_scan": False, "local_server_vector": True, "binder_called": False, "full_filter_executed": False}
