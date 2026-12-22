"""Trace the S1154 Nordic sample timestamp without running a kernel or accessing a device."""
from __future__ import annotations

import struct


def clock_evidence(kernel: bytes, command: bytes) -> dict:
    """Check the kernel time source and replay the SPI timestamp through the userspace ring."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_PC, UC_ARM64_REG_SP

    def export(slot, name, target):
        rel, label = struct.unpack_from("<ii", kernel, slot)
        if slot + rel != target or not kernel.startswith(name + bytes(1), slot+4+label):
            raise ValueError("Unexpected S1154 timekeeping export")

    export(0x1c8ed78, b"ktime_get_with_offset", 0xf5830)
    export(0x1c8ed20, b"ktime_get_boot_fast_ns", 0xf5408)
    base = 0xffffff8008080000
    # IRQ takes the branch with w0 == 1. The second relocated entry of
    # ktime_get_with_offset's table points at the boot-fast offset.
    address, kind, value = struct.unpack_from("<3Q", kernel, 0x1e1db30)
    if (address-base, kind, value-base) != (0x137a8c0, 1027, 0x229fca0):
        raise ValueError("Unexpected S1154 boot offset relocation")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    for addr in (0xf5000, 0x7c2000, 0x7c3000, 0x137a000, 0x3000):
        cpu.mem_map(addr, 4096)
        src = command if addr == 0x3000 else kernel
        cpu.mem_write(addr, src[addr:addr+4096])
    cpu.mem_map(0x205d000, 4096)
    cpu.mem_map(0x229f000, 4096)
    cpu.mem_map(0x2312000, 4096)
    cpu.mem_map(0x40000, 0x8000)
    stack, state, ring = 0x47000, 0x40000, 0x41000
    cpu.reg_write(UC_ARM64_REG_SP, stack)

    def put(addr, val):
        cpu.mem_write(addr, struct.pack("<Q", val))

    def run(start, end, args):
        for reg, val in args.items():
            cpu.reg_write(UC_ARM64_REG_X0 + reg, val)
        cpu.emu_start(start, end, count=96)
        if cpu.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError(f"Unexpected S1154 clock path at {start:#x}")

    def reg(index):
        return cpu.reg_read(UC_ARM64_REG_X0 + index)

    put(address-base, value-base)
    put(value-base, 90_000_000_000)
    run(0x7c3a60, 0xf5830, {0: 1})
    run(0xf5834, 0xf5854, {})
    offset_ptr = reg(19)
    run(0xf5460, 0xf5480, {})
    if offset_ptr != value-base or reg(13) != 90_000_000_000:
        raise ValueError("Receiver and boot-fast clock use different offsets")
    # Replay the post-clock store and the timestamp reconstruction. The
    # calls for GPIO, SPI, locks, memcpy and system time itself are not run.
    irq = 100_000_000_000
    run(0x7c3a6c, 0x7c3a70, {0: irq, 19: state})
    run(0x7c2f64, 0x7c2f70, {8: 0x2312000, 19: state})
    put(0x23120d0, ring)
    put(state+0xc8, 1)
    put(0x43000, ring)
    for latest, packet, lag in ((15, 15, 0), (234, 231, 300000),
                                (1, 0xfffffffe, 300000), (43000, 0, 5032704)):
        cpu.mem_write(ring, bytes([99, 99]))
        put(stack+0x34, latest)
        put(0x44000, packet)
        run(0x7c2f90, 0x7c301c, {0: 0x44000, 19: state})
        if reg(0) != ring+20 or reg(2) != 26:
            raise ValueError("Unexpected SPI packet layout")
        run(0x7c3020, 0x7c3030, {})
        run(0x3818, 0x38a4, {1: 0x45000, 2: 0x45008, 19: 0x43000})
        if (reg(1) != ring+20 or reg(2) != 26 or
                cpu.mem_read(0x45000, 9) != struct.pack("<QB", irq-lag, 26)):
            raise ValueError("Unexpected Nordic sample timestamp")
    return {"source": "CLOCK_BOOTTIME", "kernel_tick_ns": 100000,
            "lag_arithmetic_bits": 32, "hal_replaced_low_bits": 8,
            "target": "CLOCK_MONOTONIC", "device_measured": False}
