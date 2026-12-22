"""Compare board identity queries to the stock encoder and replay the kernel's response formats."""
from __future__ import annotations

import struct


def stock_requests(command: bytes, *, pairing: bool = False) -> dict[int, bytes]:
    """Execute S1154 query selection through the format arguments, without invoking sysfs."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_PC, UC_ARM64_REG_SP

    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x1000, 0x4000)
    cpu.mem_write(0x1000, command[0x1000:0x4000])
    cpu.reg_write(UC_ARM64_REG_SP, 0x4800)

    def run(start, end, args):
        for reg, number in args.items():
            cpu.reg_write(UC_ARM64_REG_X0 + reg, number)
        cpu.emu_start(start, end, count=32)
        if cpu.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError("Unexpected S1154 command selection")

    def word():
        fmt = cpu.reg_read(UC_ARM64_REG_X0 + 3)
        if command[fmt:fmt+4] != b"%x\n\0":
            raise ValueError("Unexpected S1154 command format")
        return command[fmt:fmt+3] % cpu.reg_read(UC_ARM64_REG_X0 + 4)

    def encode():
        run(0x29f0, 0x2a00, {21: cpu.reg_read(UC_ARM64_REG_X0), 22: cpu.reg_read(UC_ARM64_REG_X0+1),
                              20: cpu.reg_read(UC_ARM64_REG_X0+2)})
        run(0x2a30, 0x2a48, {})
        return word()

    if pairing:
        # Resolve only the two private cache slots used before write_command.
        # Stop at its entry. The original function never opens a real file.
        cpu.mem_write(0x4278, command[0x4278:0x4284])
        cpu.mem_map(0x5000, 0x1000)
        cpu.mem_write(0x5250, struct.pack("<QQQ", 0x5400, 0, 0x5404))
        controls = {}
        for op, entry in ((3, 0x4278), (4, 0x427c), (25, 0x4280)):
            for side in (0, 1):
                run(entry, 0x2980, {0: side})
                controls[op << 8 | side] = encode()
        return controls

    run(0x2f0c, 0x2f18, {})
    words = {1: encode()}
    for channel, selector in enumerate((2, 4)):
        run(0x346c, 0x34e8 if not channel else 0x3548, {20: selector, 0: 1})
        label = cpu.reg_read(UC_ARM64_REG_X0 + 1)
        if command[label:label+4] != (b"LMAC", b"RMAC")[channel]:
            raise ValueError("Unexpected S1154 address selector")
        run(0x3674, 0x36a4, {20: selector})
        words[2 << channel] = word()
        run(0x313c, 0x3160, {20: channel, 0: 1})
        label = cpu.reg_read(UC_ARM64_REG_X0 + 1)
        if command[label:label+3] != (b"LSN", b"RSN")[channel]:
            raise ValueError("Unexpected S1154 serial selector")
        run(0x3238, 0x3270, {19: channel})
        words[8 << channel] = word()
    return words


def kernel_replies(code: bytes, command: bytes):
    """Replay S1154 request dispatch, SPI packing, response decoding and destructive read."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_X29, UC_ARM64_REG_SP, UC_ARM64_REG_PC

    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    for addr, length in ((0x7c2000, 8192), (0x1744000, 4096), (0x1ad3000, 8192)):
        cpu.mem_map(addr, length)
        cpu.mem_write(addr, code[addr:addr+length])
    glob, device, stack = 0x2312000, 0x40000, 0x41000
    cpu.mem_map(glob, 4096)
    cpu.mem_map(device, 8192)
    cpu.mem_write(glob+0xc0, struct.pack("<Q", device))
    cpu.reg_write(UC_ARM64_REG_SP, stack)
    cpu.reg_write(UC_ARM64_REG_X29, stack+256)
    words = stock_requests(command)

    def run(start, end, **regs):
        for key, val in regs.items():
            cpu.reg_write(UC_ARM64_REG_X0+int(key[1:]), val)
        cpu.emu_start(start, end, count=96)
        if cpu.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError(f"Unexpected S1154 request path from {start:#x}")

    def args(first, count):
        return [cpu.reg_read(UC_ARM64_REG_X0+i) for i in range(first, first+count)]

    def clear(address, size):
        if args(0, 3) != [address, 0, size]:
            raise ValueError("Unexpected S1154 clear operation")
        cpu.mem_write(address, bytes(size))

    def issue(word):
        cpu.mem_write(stack+12, struct.pack("<I", word))
        cpu.mem_write(stack+16, bytes(4))
        run(0x7c3700, 0x7c3750, x21=glob)
        if cpu.mem_read(device+0xa4, 4) != struct.pack("<I", word):
            raise ValueError("Unexpected jsrequest command word")
        # Load the worker's saved request and execute both byte selectors.
        run(0x7c2a9c, 0x7c2aa8)
        cpu.mem_write(device+0xe4, bytes(8))
        run(0x7c2adc, 0x7c2af8)
        run(0x7c2b0c, 0x7c2c4c, x19=device)
        wire = bytes(cpu.mem_read(device+0xe4, 3))
        if wire != bytes([0xa8, word >> 24, word & 255]):
            raise ValueError("Unexpected request on SPI")
        # Emulate only the memcpy at the successful transfer boundary.
        run(0x7c307c, 0x7c30a4)
        dst, src, length = args(0, 3)
        if dst != glob+0xd8 or length != 4 or any(cpu.mem_read(device+0xa4, 4)):
            raise ValueError("Unexpected S1154 request handoff")
        cpu.mem_write(dst, bytes(cpu.mem_read(src, length)))
        return wire

    def receive(wire, selector, payload=b"", *, mismatch=False, bad_length=False):
        # The first byte in the simulated reply is the echoed operation,
        # followed by three fields and a payload size. No SPI device is used.
        op = wire[1]
        cpu.mem_write(device+0x1e3, bytes([op, selector, 0, 0, len(payload)]) + payload)
        run(0x7c2cec, 0x7c2d14, x2=0, x19=device)
        clear(stack+192, 4)
        if bad_length:
            is_mac = op == 0x9b
            run(0x7c2d18, 0x7c2ec4 if is_mac else 0x7c2ee4)
            clear(glob+{0x9b: 0x90, 0x94: 0x70, 0x96: 0x80}[op], 6 if is_mac else 13)
        else:
            run(0x7c2d18, 0x7c2ef8)
        expected = 0 if mismatch else (op << 24) | selector
        if cpu.mem_read(device+0xa8, 4) != struct.pack("<I", expected):
            raise ValueError("Unexpected S1154 ACK selection")
        run(0x7c2ef8, 0x7c2f08)
        clear(glob+0xd8, 4)

    def consume(stop, count=0):
        run(0x7c3398, stop, x20=glob)
        if any(cpu.mem_read(device+0xa8, 4)):
            raise ValueError("S1154 failed to consume ACK")
        address, = args(2, 1)
        fmt = code[address:code.index(b"\0", address)]
        values = args(3, min(5, count))
        if count == 6:
            values.append(struct.unpack("<I", cpu.mem_read(stack, 4))[0])
            run(0x7c3610, 0x7c3620)
            clear(glob+0x90, 6)
        return fmt if not count else fmt % tuple(values)

    states, addresses, serials = [], [], []
    for i in range(4):
        wire = issue(int(words[1], 16))
        receive(wire, i)
        states.append(consume(0x7c3458, 2))
        if cpu.mem_read(device+0xac, 1)[0] != i:
            raise ValueError("Unexpected receiver state bits")
    empty = consume(0x7c33e0)
    for selector in (1, 2, 4):
        word = int(words[selector], 16) if selector != 1 else 0x9b000001
        wire = issue(word)
        sample = bytes([2, 0, 0, 0, 0, selector])
        receive(wire, selector, sample)
        addresses.append(consume(0x7c35f0, 6))
    for side in (0, 1):
        slot = glob+0x70+16*side
        specimen = (b"L" if side == 0 else b"R") + b"0123456789AB"
        wire = issue(int(words[8 << side], 16))
        receive(wire, 0, specimen)
        fmt = consume(0x7c3570)
        if args(3, 1) != [slot] or cpu.mem_read(slot, 14) != specimen + b"\0":
            raise ValueError("S1154 serial selected a different side")
        serials.append(fmt % bytes(cpu.mem_read(slot, 13)))

    # Filtering is by opcode alone. An RMAC response is exposed during
    # LMAC, whereas a response from a different opcode is discarded.
    mac = issue(int(words[2], 16))
    receive(mac, 4, sample)
    if consume(0x7c35f0, 6) != addresses[2]:
        raise ValueError("Review S1154 selector validation")
    issue(int(words[1], 16))
    receive(mac, 4, sample, mismatch=True)
    if consume(0x7c33e0) != empty or empty != b"no need to ack\n":
        raise ValueError("Unexpected empty polling behavior")

    for kind, offset, size in ((2, 0x90, 6), (8, 0x70, 13), (16, 0x80, 13)):
        cpu.mem_write(glob+offset, b"A"*size)
        wire = issue(int(words[kind], 16))
        receive(wire, wire[2], bytes(size-1), bad_length=True)
        if any(cpu.mem_read(glob+offset, size)):
            raise ValueError("Short identity reused an old value")
        if kind == 2:
            if consume(0x7c35f0, 6) != b"LMAC:000000000000\n":
                raise ValueError("Invalid MAC not cleared")
        else:
            consume(0x7c3570)
    pairing = {}
    for key, request in stock_requests(command, pairing=True).items():
        op, channel = divmod(key, 256)
        wire = issue(int(request, 16))
        if wire != bytes([0xa8, 0x80 | op, channel]):
            raise ValueError("Unexpected S1154 pairing channel")
        receive(wire, channel)
        ack = consume(0x7c3458, 2)
        if ack != b"requestType:%d ack:1\n" % op:
            raise ValueError("Unexpected S1154 pairing ACK")
        pairing[op, channel] = request, ack
    return (states, empty, addresses, serials, pairing), {
        "pairing_commands": len(pairing), "pairing_ack_has_channel": False,
        "stock_spi_requests": len(words), "cross_opcode_dropped": True,
        "cross_side_mac_visible": True, "short_payloads_cleared": 3,
        "hardware_io": False,
    }


def discover(cpu, call, check, base, replies, command, replacement):
    states, empty, (host, left, right), serials = replies[:4]
    words = stock_requests(command)
    owner, packet, data, inventory = base, base+256, base+512, base+1024
    responses = {2: left, 4: right, 8: serials[0], 16: serials[1]}
    busy, stale, invalid, unknown = (0xfffffff9, 0xfffffffa, 0xfffffff3, 0xfffffff2)

    def request():
        sequence, kind, text = struct.unpack("<QI12s", cpu.mem_read(packet, 24))
        if text != words.get(kind, b"").ljust(12, b"\0"):
            raise ValueError("Query differs from S1154 encoder")
        return sequence, kind

    def start(mask, first):
        return call("discover", owner, mask, first, packet)

    def answer(seq, response, source=2):
        cpu.mem_write(data, response)
        return call("discover_reply", owner, seq, source, data, len(response), packet)

    def drain(seq, value):
        cpu.mem_write(data, value)
        return call("discover_drain", owner, seq, data, len(value))

    def snapshot():
        result = call("inventory", owner, inventory)
        mask, count = struct.unpack("<II", cpu.mem_read(inventory, 8))
        if count > 2 or any(cpu.mem_read(inventory+8+784*count, 784*(2-count))):
            raise ValueError("Paired list retained an old record")
        records = [bytes(cpu.mem_read(inventory+8+784*i, 784)) for i in range(count)]
        return result, mask, records

    no_sample = 0xfffffff5

    def poll(sequence):
        return (answer(sequence, empty) == no_sample and request() == (0, 0)
                and start(3, 0) == busy and drain(sequence, empty) == stale)

    records = []
    for first in (0, 1):
        for mask in range(4):
            cpu.mem_write(owner, bytes(120))
            check(snapshot() == (unknown, 0, []) and start(3, first) == 0 and request() == (1, 1),
                  f"unknown before first reply {mask}/{first}")
            sequence = 1
            check(poll(sequence), f"empty status poll is nonterminal {mask}/{first}")
            check(answer(sequence, states[mask]) == 0, f"one status for two hands {mask}/{first}")
            for c in (first, 1-first):
                if not mask & (1 << c):
                    continue
                for kind in (2 << c, 8 << c):
                    sequence += 1
                    check(request() == (sequence, kind) and poll(sequence)
                          and answer(sequence, responses[kind]) == 0,
                          f"stock radio query {mask}/{first}/{kind}")
                rc, known, current = snapshot()
                check(known & (1 << c) and len(current) >= 1 and (not rc or rc == unknown),
                      f"resolved side independent {mask}/{first}/{c}")
            rc, known, paired = snapshot()
            expected = [c for c in (0, 1) if mask & (1 << c)]
            check(not rc and known == 3 and request() == (0, 0) and len(paired) == len(expected)
                  and all(rec[16] == 0 and rec[24:37] == serials[c][4:17]
                          and int.from_bytes(rec[8:16], 'little') == int(responses[2 << c][5:17], 16)
                          for c, rec in zip(expected, paired)), f"confirmed paired list {mask}/{first}")
            if mask == 3:
                records = paired

    check(start(1, 0) == 0 and request() == (6, 1) and snapshot() == (unknown, 2, records[1:]),
          "targeted refresh keeps confirmed right")
    check(answer(6, states[3]) == 0 and request() == (7, 2) and answer(7, empty, 0) == unknown
          and request() == (0, 0) and start(1, 0) == busy and answer(7, left) == stale,
          "untagged timeout prevents reply aliasing")
    check(drain(7, empty) == no_sample and start(1, 0) == busy, "empty after timeout still quarantined")
    check(drain(6, left) == stale and drain(7, host) == invalid and drain(7, right) == invalid
          and start(1, 0) == busy and drain(7, left) == 0 and drain(7, left) == stale
          and snapshot() == (unknown, 2, records[1:]), "late identity consumed once without activation")
    check(start(1, 0) == 0 and request() == (8, 1) and answer(8, states[2]) == 0
          and snapshot() == (0, 3, records[1:]), "only fresh unbound response completes list")
    # Match the later stock input exercise, where the right side has been
    # replaced. A dual status change also requires a new left identity.
    check(start(2, 1) == 0 and request() == (9, 1) and answer(9, states[3]) == 0
          and request() == (10, 4) and answer(10, replacement) == 0 and request() == (11, 16)
          and answer(11, serials[1]) == 0 and snapshot()[:2] == (unknown, 2)
          and request() == (12, 2) and answer(12, left) == 0 and request() == (13, 8)
          and answer(13, serials[0]) == 0 and request() == (0, 0), "replacement and newly bound other side")
    rc, known, updated = snapshot()
    check(not rc and known == 3 and len(updated) == 2 and updated[0] == records[0]
          and updated[1][8:16] != records[1][8:16], "retire old address on replacement")
    return updated


def verify_lists(sources, lists) -> dict:
    """Inspect the stock server callback at both Parcel call boundaries, without Binder I/O."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_SP, UC_ARM64_REG_PC
    from vrx_sensor_start import called_import, imports
    from vrx_sources import PRO, Q2

    path = "/lib64/vendor.oculus.hardware.sensors@1.0.so"
    transport = sources.read(PRO, "odm", path)
    for model in (PRO, Q2):
        for part in ("odm", "system_ext"):
            other = sources.read(model, part, path)
            for start, end in ((0xc6300, 0xc6494), (0xd047c, 0xd05bc), (0x154490, 0x1544c8)):
                if transport[start:end] != other[start:end]:
                    raise ValueError("Review controller list dispatch on " + model + "/" + part)
    symbols = dict(imports(transport))
    if (struct.unpack_from("<Q", transport, 0x1544c0) != (0xd047c,) or
            not transport.startswith(b"getPairedControllers: _hidl_cb not called", 0x69d9c) or
            not transport.startswith(b"getPairedControllers: _hidl_cb called a second time", 0x63dcc) or
            called_import(transport, symbols, 0xc648c) != "__android_log_assert" or
            called_import(transport, symbols, 0xd05b8) != "__android_log_assert" or
            "Parcel11writeBuffer" not in called_import(transport, symbols, 0xd04f8) or
            "Parcel19writeEmbeddedBuffer" not in called_import(transport, symbols, 0xd0538)):
        raise ValueError("Unexpected paired list server ABI")

    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    for page in (0xc6000, 0xd0000):
        cpu.mem_map(page, 4096)
        cpu.mem_write(page, transport[page:page+4096])
    obj, seen, parcel, vec, stack = 0x100000, 0x100100, 0x100200, 0x100300, 0x100800
    cpu.mem_map(obj, 4096)
    cpu.reg_write(UC_ARM64_REG_SP, stack)
    cpu.mem_write(obj+8, struct.pack("<QQ", seen, parcel))
    cpu.mem_write(parcel, struct.pack("<Q", parcel+16))

    def run(start, end, **regs):
        for key, value in regs.items():
            cpu.reg_write(UC_ARM64_REG_X0 + int(key[1:]), value)
        cpu.emu_start(start, end, count=20)
        if cpu.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError("Invalid callback path")

    def reg(i):
        return cpu.reg_read(UC_ARM64_REG_X0+i)

    run(0xc642c, 0xc6478)  # missing callback
    sizes = []
    for header, payload in lists:
        cpu.mem_write(vec, header)
        cpu.mem_write(seen, bytes(1))
        run(0xd049c, 0xd04bc, x0=obj, x1=vec)
        if cpu.mem_read(seen, 1) != b"\x01":
            raise ValueError("Callback not marked as consumed")
        run(0xd04e0, 0xd04f8)
        if (reg(0), reg(1), reg(2)) != (parcel+16, vec, 16):
            raise ValueError("Invalid HIDL vector header")
        run(0xd0510, 0xd0538)
        if (reg(0), reg(1), reg(2), reg(5)) != (parcel+16, struct.unpack_from("<Q", header)[0], len(payload), 0):
            raise ValueError("Invalid embedded paired-controller data")
        sizes.append(reg(2))
        run(0xd049c, 0xd05a4, x0=obj, x1=vec)  # repeat callback
    if sizes != [1568]*5 + [784]*3 + [0]*2:
        raise ValueError("Unexpected paired list transitions")
    return {"hidl_vector_callbacks": len(sizes), "header_bytes": 16, "embedded_bytes": sizes,
            "checked_callback_guards": True, "parcel_io": False}
