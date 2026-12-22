"""Check v74's two implementations of the controller IMU field conversion."""
from __future__ import annotations

import struct


def alignment_diagnostic(sources) -> dict:
    """Locate the Q2 headset/controller delta warning, independent of pose validity."""
    import hashlib
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_X2, UC_ARM64_REG_X21, UC_ARM64_REG_X29
    from vrx_constellation import DECODERS
    from vrx_sources import Q2

    engine = sources.read(Q2, "system_ext", "/lib64/libtrackingengines.so")
    if hashlib.sha256(engine).hexdigest() != DECODERS[Q2].sha256:
        raise ValueError("Unexpected controller tracking engine")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    page, state = 0x1fb1000, 0x100000
    cpu.mem_map(page, 4096)
    cpu.mem_write(page, engine[page:page+4096])
    cpu.mem_map(state, 4096)
    cpu.reg_write(UC_ARM64_REG_X21, state)
    cpu.reg_write(UC_ARM64_REG_X29, state + 0x100)
    cpu.emu_start(0x1fb17ec, 0x1fb17f4, count=2)
    if not engine.startswith(b"{}Controller tracking data timestamps are not aligned with headset timestamps.",
                             cpu.reg_read(UC_ARM64_REG_X2)):
        raise ValueError("Unknown Q2 warning")
    latest = 2_000_000_000
    limit = 500_000_000
    for delta in (-limit-1, -limit, -1, 0, 1, limit, limit+1):
        cpu.mem_write(state, struct.pack("<q", latest + delta))
        cpu.mem_write(state + 0x28, struct.pack("<q", latest))
        cpu.emu_start(0x1fb1730, 0x1fb18d0, count=9)
        if cpu.reg_read(UC_ARM64_REG_PC) != (0x1fb1754 if abs(delta) > limit else 0x1fb18d0):
            raise ValueError("Unexpected controller timestamp diagnostic threshold")
    # The warning call, when enabled, rejoins the common path.
    cpu.emu_start(0x1fb1800, 0x1fb18d0, count=1)
    if cpu.reg_read(UC_ARM64_REG_PC) != 0x1fb18d0:
        raise ValueError("Review Q2 timestamp warning continuation")
    return {"warning_above_ticks": limit, "comparison": "absolute", "warning_rejoins_reader": True,
            "pose_timeout_verified": False, "unit_verified": False}


def decode_tracking_state(cpu, run, reg, tracker, stack):
    """Replay the diagnostic formatter. Observe the arguments to JsonCpp, not formatted text."""
    from unicorn import UC_HOOK_CODE
    from unicorn.arm64_const import UC_ARM64_REG_D0, UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_X29
    from vrx_sensor_start import called_import, imports

    # The controller callback copies the converted record into the tracking
    # update. Give the reader that payload, not the FMQ or SDK input pointer.
    cpu.reg_write(UC_ARM64_REG_X29, stack + 0x1e0)
    run(0x87844, 0x87868, {19: stack, 23: stack + 0x10})
    if (cpu.mem_read(stack + 0x120, 96) != cpu.mem_read(stack + 0xc0, 96)
            or cpu.mem_read(stack + 0x1d0, 4) != struct.pack("<I", 1)):
        raise ValueError("Unexpected controller update variant")
    # The reader uses its own snapshot layout, with the variant index at
    # payload+104. This does not exercise the intervening service or engine.
    slot = 0x109000
    cpu.mem_write(slot + 8, bytes(cpu.mem_read(stack + 0x120, 96)))
    cpu.mem_write(slot + 0x70, bytes(cpu.mem_read(stack + 0x1d0, 4)))
    run(0x81808, 0x8184c, {12: slot, 23: stack + 0x200})
    fields, values = {}, []
    symbols = dict(imports(tracker))

    def observe(uc, addr, size, user):
        ret = uc.reg_read(UC_ARM64_REG_LR)
        name = called_import(tracker, symbols, ret - 4)
        if name == "_ZN4Json5ValueC1Ed":
            values.append(struct.unpack("<d", struct.pack("<Q", uc.reg_read(UC_ARM64_REG_D0)))[0])
        elif name in ("_ZN4Json5ValueC1Eb", "_ZN4Json5ValueC1El"):
            values.append(reg(1))
        elif name == "_ZN4Json5ValueixEPKc":
            key = tracker[reg(1):tracker.index(0, reg(1))].decode("ascii")
            fields[key] = values.copy()
            values.clear()
        elif name not in ("_ZN4Json5ValueC1ENS_9ValueTypeE", "_ZN4Json5ValueaSEOS0_",
                           "_ZN4Json5ValueD1Ev", "_ZN4Json5Value6appendEOS0_"):
            raise ValueError("Unexpected tracking state formatter call: " + name)
        uc.reg_write(UC_ARM64_REG_PC, ret)

    hook = cpu.hook_add(UC_HOOK_CODE, observe, begin=0x144580, end=0x144650)
    try:
        run(0x818bc, 0x81dac, {})
    finally:
        cpu.hook_del(hook)
    return fields


def compare_imu(cpu, run, reg, wrapper, tracker, identity, table, devices, stop, imu_wire, stream_request):
    """Reuse the devices created from the paired records in the controller probe."""
    for addr, image in ((0x71000, wrapper), (0x87000, tracker), (0x81000, tracker), (0x144000, tracker)):
        cpu.mem_map(addr, 4096)
        cpu.mem_write(addr, image[addr:addr+4096])
    if struct.unpack_from("<3Q", wrapper, 0xb9180 + 0x78) != (0x69590, 0x69240, 0x693e8):
        raise ValueError("Review the v74 controller stream interfaces")
    if not tracker.startswith(b"IMU\0", 0x3e80d):
        raise ValueError("Review controller callback type")

    # Keep the two FMQ spans non-contiguous. The read cursor may wrap in
    # the middle of a batch. These are independent records, never a pair.
    stack, listener, obj, sdk = 0x10f000, 0x10d000, 0x10d200, 0x10d400
    spans = [0x10e000, 0x10e300]
    cpu.mem_write(obj+0x70, struct.pack("<Q", listener))
    cpu.mem_write(listener, struct.pack("<Q", listener+0x10))
    cpu.mem_write(listener+8, struct.pack("<Q", table))
    cpu.mem_write(stack, struct.pack("<4Q", spans[0], 1, spans[1], 1))
    run(0x71658, 0x71698, {20: obj})
    span_list = reg(1)
    if cpu.mem_read(span_list, 16) != struct.pack("<QQ", 2, stack+0x30):
        raise ValueError("Unexpected v74 FMQ span layout")
    run(0xafb68, 0xafbe4, {0: listener, 1: span_list})
    for side, address in enumerate(spans):
        if side:
            run(0xafbc4, 0xafbe4, {})
        if reg(23) != address or reg(21) != table:
            raise ValueError("Unexpected v74 IMU stride or span")
    run(0xafbc4, 0xafd44, {})

    for channel, key in identity.items():
        device = devices + channel*0x400
        wire = spans[channel]
        # Verify offsets only. Distinct tags are never submitted to hardware.
        tags = bytearray(range(96))
        tags[:8] = key
        struct.pack_into("<f", tags, 40, 12.25 + channel)
        struct.pack_into("<3Q", tags, 8, 11, 22, 33)
        struct.pack_into("<6f", tags, 44, 1, 2, 3, 4, 5, 6)
        struct.pack_into("<3f", tags, 72, 7, 8, 9)
        tags[68] = channel  # exercise absent and present magnetometer samples
        cpu.mem_write(wire, bytes(tags))
        stream_request(channel, False)
        run(0xafbe8, 0xafcdc, {21: table, 23: wire})
        stream_request(channel, True)
        # The preceding replay translated the same block past our new
        # breakpoint. Discard only that translation before changing stops.
        cpu.ctl_remove_cache(0xafbe8, 0xafcdc)
        run(0xafbe8, 0xafc48, {21: table, 23: wire})
        if reg(8) != device:
            raise ValueError("Unexpected IMU hand")
        # At 0xafc48 the stream flag replaces the pointer in w8.
        run(0xafc48, 0xafc50, {})
        cpu.mem_write(wire, bytes(8))
        run(0xafbe8, 0xafce8, {21: table, 23: wire})
        cpu.mem_write(wire, bytes(tags))

        # No actual callback or engine call. Execute the independent SDK
        # transform and the conversion inlined into Quest 2's listener.
        cpu.mem_write(sdk, bytes(96))
        run(0x235a8, stop, {0: wire, 8: sdk})
        cpu.mem_write(stack+0xc0, bytes([0xa5])*96)
        run(0x876b8, 0x8772c, {20: wire, 23: stack+0x10})
        expected = bytearray(96)
        expected[:3] = bytes([1, 1, tags[68]])
        expected[8:16] = key
        expected[16:40] = tags[44:68]
        expected[40:52] = tags[72:84]
        struct.pack_into("<d", expected, 56, 12.25 + channel)
        expected[64:88] = tags[8:32]
        expected[88:] = bytes([255])*8
        if cpu.mem_read(sdk, 96) != expected or cpu.mem_read(stack+0xc0, 96) != expected:
            raise ValueError("Controller IMU conversion differs between v74 clients")
        fields = decode_tracking_state(cpu, run, reg, tracker, stack)
        wanted = {"accelValid": [1], "gyroValid": [1], "magValid": [channel],
                  "accel": [1, 2, 3], "gyro": [4, 5, 6], "temperature": [12.25 + channel],
                  "captureTimestamp": [11], "captureTimestampInProcessingClockDomain": [22],
                  "processingStartTimestamp": [2**64 - 1]}
        if channel:
            wanted["mag"] = [7, 8, 9]
        if fields != wanted:
            raise ValueError("Unexpected Quest 2 controller IMU diagnostic fields")
    # Replay the actual ARM64 queue readback through the two stock conversions.
    # The first two records intentionally have equal times on opposite hands.
    for index in range(len(imu_wire) // 96):
        raw = imu_wire[index*96:(index+1)*96]
        if raw[:8] != identity[index % 2] or raw[24] != index or raw[-1] != 0x5a:
            raise ValueError("Hand IMU queue lost an identity or reordered a sample")
        cpu.mem_write(wire, raw)
        run(0x235a8, stop, {0: wire, 8: sdk})
        run(0x876b8, 0x8772c, {20: wire, 23: stack + 0x10})
        actual = cpu.mem_read(sdk, 96)
        if (actual != cpu.mem_read(stack+0xc0, 96) or actual[:3] != bytes([1, 1, 0])
                or actual[8:16] != raw[:8] or actual[16:40] != raw[44:68]
                or actual[64:88] != raw[8:32] or struct.unpack_from("<d", actual, 56) != (12.25,)):
            raise ValueError("Controller IMU FMQ readback changed in the stock conversion")
    return {"wire_bytes": 96, "converted_bytes": 96, "split_spans": 2,
            "controller_id_offset": 0, "metadata_offsets": [8, 16, 24], "scalar_offset": 40,
            "vector_offsets": [44, 56, 72], "byte_offset": 68,
            "stream_gate": True, "arm64_conversions_match": True,
            "tracking_state_wire_offsets": {"captureTimestamp": 8, "captureTimestampInProcessingClockDomain": 16,
                                            "temperature": 40, "accel": 44, "gyro": 56, "magValid": 68, "mag": 72},
            "fmq_replayed_records": len(imu_wire) // 96,
            "processing_start_unset": True, "unidentified_metadata_offset": 24,
            "axes_and_units_verified": False, "clock_verified": False}
