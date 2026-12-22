"""Exercise v74 controller input consumers using the board encoder's ARM64 output."""
from __future__ import annotations

import hashlib
import struct

from vrx_sources import PRO, Q2, Sources


def inspect_buttons(sources: Sources, fixtures: list, wrapper: bytes, paired_records: list[bytes],
                    live_records: list, imu_wire: bytes) -> tuple[dict, dict]:
    """Run the real wrapper, trackingservice switch decoder and SDK field conversion."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_X0, UC_ARM64_REG_LR,
                                     UC_ARM64_REG_SP, UC_ARM64_REG_X29, UC_ARM64_REG_TPIDR_EL0)

    from vrx_sensor_start import called_import, imports

    cms = sources.read(PRO, "system_ext", "/lib64/libcmsservice-headset.so")
    wrapper_calls = dict(imports(wrapper))
    if (called_import(wrapper, wrapper_calls, 0x6f8c0) != "memcpy" or
            called_import(wrapper, wrapper_calls, 0x6f8dc) != "strncpy" or
            not called_import(cms, dict(imports(cms)), 0xcf2f0).endswith("6assignEPKc")):
        raise ValueError("Review v74 paired serial transfers")
    tracker = sources.read(Q2, "system_ext", "/bin/trackingservice")
    pro_tracker = sources.read(PRO, "system_ext", "/bin/trackingservice")
    if (tracker[0x876b8:0x8772c] != pro_tracker[0x9eb28:0x9eb9c] or
            tracker[0xafbe8:0xafc50] != pro_tracker[0xc5a1c:0xc5a84]):
        raise ValueError("Review Pro and Quest 2 IMU callbacks independently")
    utils_path = "/lib64/libremotedeviceutils.so"
    utils = sources.read(Q2, "system_ext", utils_path)
    if (utils != sources.read(PRO, "system_ext", utils_path) or
            hashlib.sha256(utils).hexdigest() != "2a1c329b3653560990e56459790a4e401c8065da52c1e3907352ae078b821e7d"):
        raise ValueError("Unexpected controller model or handedness library")
    producer = sources.read(Q2, "odm", "/bin/hw/vendor.oculus.hardware.sensors@1.0-service")
    if hashlib.sha256(producer).hexdigest() != "ef5ece1f0838da4a303d51d87a1762e128cc74724a71994b371ca5ac7ae1e347":
        raise ValueError("Review v74 controller producer")
    path = "/lib64/libsensordatatransforms.so"
    transform = sources.read(Q2, "system_ext", path)
    if (hashlib.sha256(tracker).hexdigest() != "ca55396b15f2bc6178e0e3b0028d1fc82ee8f952af1412785bddbb57eceaca09"
            or transform != sources.read(PRO, "system_ext", path)
            or hashlib.sha256(transform).hexdigest() != "6fa88a5c4024a0542a91c73e1eda56baa119832099c9e5bdb6259717d33e42cc"):
        raise ValueError("Review v74 controller consumers")

    # Read the enum names used by trackingservice's own event formatter.
    names = {}
    for i in range(13):
        mask, offset = struct.unpack_from("<QQ", tracker, 0x14d468 + 16*i)
        names[tracker[offset:tracker.index(0, offset)].decode("ascii")] = mask

    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    for addr, image in ((0xd8000, producer), (0x74000, wrapper),
                        (0x6f000, wrapper), (0xce000, cms), (0xcf000, cms),
                        (0x9f000, tracker), (0xa0000, tracker), (0xa4000, tracker),
                        (0x6000, utils), (0xa000, utils), (0xb000, utils),
                        (0xaf000, tracker), (0xb0000, tracker), (0xe7000, tracker),
                        (0xe8000, tracker), (0xeb000, tracker), (0xd000, transform), (0x23000, transform)):
        cpu.mem_map(addr, 4096)
        cpu.mem_write(addr, image[addr:addr+4096])
    cpu.mem_map(0x29000, 4096)
    cpu.mem_map(0x100000, 0x10000)
    start, end, wire, callback, devices, sdk, stop = (0x100000, 0x100020, 0x101000, 0x102000,
                                                      0x103000, 0x104000, 0x105000)
    cpu.reg_write(UC_ARM64_REG_TPIDR_EL0, 0x108000)

    def run(entry, finish, args):
        for number, value in args.items():
            cpu.reg_write(UC_ARM64_REG_X0 + number, value)
        cpu.reg_write(UC_ARM64_REG_SP, 0x10f000)
        cpu.reg_write(UC_ARM64_REG_LR, stop)
        cpu.emu_start(entry, finish, count=1024)
        if cpu.reg_read(UC_ARM64_REG_PC) != finish:
            raise ValueError(f"v74 input branch left expected path at {entry:#x}")

    # trackingservice has another per-device gate after CMS slot assignment.
    # Execute the original checks without registering a service or changing its state.
    table, status = 0x106000, 0x107000
    identity = {channel: raw[:8] for channel, raw, _, _ in fixtures}
    if set(identity) != {0, 1} or len(set(identity.values())) != 2:
        raise ValueError("Missing or duplicate controller identities")
    # The CMS slot (right 0, left 1) and the tracking hand enum (unknown 0,
    # left 1, right 2) are distinct. Decode the actual flags rather than
    # substituting the CMS slot in the tracker.
    jedi, label, length = struct.unpack_from("<QQQ", utils, 0x16088+24)
    if jedi != 1 or utils[label:label+length] != b"JEDI":
        raise ValueError("Unexpected v74 JEDI type")
    handedness = {}
    serials = {}
    source, scratch, remote = 0x10a000, 0x10b000, 0x10c000

    def reg(number):
        return cpu.reg_read(UC_ARM64_REG_X0 + number)

    # A serial and the separate factory calibration are both consumed by
    # the ring tracker. Stop at the policy decision, never suppress failures.
    def check_calibration():
        if (not tracker.startswith(b"Could not load factory calibration for controller", 0x41c7d)
                or "ignorePopulateCalibrationFailures" not in called_import(tracker, dict(imports(tracker)), 0xe74c0)
                or "hidl_string" not in called_import(wrapper, wrapper_calls, 0x8e214)
                or struct.unpack_from("<Q", wrapper, 0xba1d8) != (0x8e1d8,)):
            raise ValueError("Review factory calibration request")
        for page in (0x6c000, 0x8e000):
            cpu.mem_map(page, 4096)
            cpu.mem_write(page, wrapper[page:page+4096])
        # Use a distinct, non-device marker at the ABI boundary. No
        # templated calibration string is ever passed into the solver.
        cpu.mem_write(source, struct.pack("<H", 0x1234))
        run(0x8e1fc, 0x8e214, {1: source})
        if reg(0) != source+8 or cpu.mem_read(0x10f008, 2) != b"\x34\x12":
            raise ValueError("Unexpected calibration header or text position")
        client, vtable = source+64, source+128
        cpu.mem_write(client, struct.pack("<Q", vtable))
        cpu.mem_write(vtable+16, struct.pack("<Q", 0x6c290))
        cpu.mem_write(vtable+0x70, struct.pack("<Q", stop))
        for channel, key in identity.items():
            device = devices + channel*0x400
            cpu.mem_write(device+16, key)
            cpu.mem_write(device+0x2b0, bytes(32))
            # Empty cache, initial request with cache policy 0.
            run(0xe71e0, 0xe71e8, {})
            run(0xe725c, 0xe727c, {19: device, 1: client})
            if reg(10) != 0x6c290 or reg(1) != int.from_bytes(key, "little") or reg(2):
                raise ValueError("Wrong address on initial factory request")
            # An empty string from a fresh callback reaches the error path.
            cpu.mem_write(0x10f008, bytes(32))
            run(0xe7280, 0xe7300, {19: device})
            run(0xe7340, 0xe7354, {})
            if reg(2) != 0x41c7d:
                raise ValueError("Unexpected controller calibration error")
            # Short and external std::string storage are separate paths.
            for layout, pointer in ((b"\x02X".ljust(24, b"\0"), device+0x2b9),
                                    (struct.pack("<QQQ", 65, 32, scratch), scratch)):
                cpu.mem_write(device+0x2b8, layout)
                run(0xe725c, 0xe7430, {19: device, 2: 0})
                run(0xe7664, 0xe7680, {19: device, 24: sdk})
                if reg(1) != pointer:
                    raise ValueError("Tracker lost calibration storage")
                # Status-update failure requests a fresh calibration even
                # when the local object already has nonempty text.
                run(0xe77a4, 0xe77b4, {19: device, 20: client, 21: 2})
                run(0xe725c, 0xe727c, {})
                if reg(2) != 1 or reg(1) != int.from_bytes(key, "little"):
                    raise ValueError("Forced calibration query used a different hand")
                cpu.mem_write(0x10f000, struct.pack("<Q", client))
                cpu.reg_write(UC_ARM64_REG_X29, 0x10f090)
                run(0x6c2ec, 0x6c320, {19: reg(2), 21: reg(1), 20: sdk})
                if reg(2) != 1 or reg(9) != stop or cpu.mem_read(reg(1), 8) != key:
                    raise ValueError("Calibration request not forwarded to streaming client")
            cpu.mem_write(device, bytes(0x400))
        return {"initial_policy": 0, "refresh_policy": 1, "empty_callback_enters_error": True,
                "controller_address_bytes": 8, "calibration_string_offset": 8,
                "factory_values_verified": False, "solver_invoked": False}

    def descriptor_rates():
        # The tracker chooses a nominal rate by exact IMU name. Emulate
        # strcmp at its two import boundaries and execute the original selects.
        symbols = dict(imports(tracker))
        if any(called_import(tracker, symbols, site) != "strcmp" for site in (0xe760c, 0xe7620)):
            raise ValueError("Unexpected tracker IMU name selection")
        rates = {}
        for model in (b"", b"ICM45688", b"ICM47688", b"unknown"):
            cpu.mem_write(scratch, model + bytes(1))
            run(0xe7600, 0xe760c, {21: scratch})
            if reg(1) != scratch or not tracker.startswith(b"ICM45688\0", reg(0)):
                raise ValueError("Unexpected tracker IMU selector")
            if model == b"ICM45688":
                run(0xe7610, 0xe7654, {0: 0})
            else:
                run(0xe7610, 0xe7620, {0: 1})
                if reg(1) != scratch or not tracker.startswith(b"ICM47688\0", reg(0)):
                    raise ValueError("Unexpected second tracker IMU selector")
                run(0xe7624, 0xe7654, {0: int(model != b"ICM47688")})
            rates[model.decode() or "empty"] = struct.unpack("<d", cpu.mem_read(0x10f098, 8))[0]
        if rates != {"empty": 500, "ICM45688": 800, "ICM47688": 800, "unknown": 500}:
            raise ValueError("Unexpected controller descriptor rate")
        return rates

    calibration = check_calibration()
    calibration["descriptor_hz"] = descriptor_rates()

    def select(record, target, arg, message):
        run(0x9ffac, target, {22: record})
        if not tracker.startswith(message + bytes(1), reg(arg)):
            raise ValueError("Unexpected controller tracking backend")

    def convert(info, paired):
        cpu.mem_write(source, info)
        cpu.mem_write(paired, bytes(792))
        run(0x6f830, 0x6f8c0, {19: source, 20: paired})
        if (reg(0), reg(1), reg(2)) != (paired+0x130, source+0x12c, 480):
            raise ValueError("Unexpected v74 paired payload")
        cpu.mem_write(reg(0), bytes(cpu.mem_read(reg(1), reg(2))))
        run(0x6f8c4, 0x6f8dc, {})
        if (reg(0), reg(1), reg(2)) != (paired+24, source+24, 16):
            raise ValueError("Unexpected serial copy")
        serial = bytes(cpu.mem_read(reg(1), reg(2))).split(bytes(1), 1)[0]
        if len(serial) != 13:
            raise ValueError("Invalid serial length")
        cpu.mem_write(reg(0), serial.ljust(16, bytes(1)))
        # Stop at libc++ assign and compare the getter's string object.
        run(0xcf2e0, 0xcf2f0, {19: remote, 20: paired, 22: remote+0x118})
        dest, string = reg(0), reg(1)
        run(0xce1a0, 0xce1a4, {0: remote})
        if reg(1) != dest or string != paired+24:
            raise ValueError("CMS changed the serial source")
        return bytes(cpu.mem_read(string, 14))

    for channel, key in identity.items():
        device = devices + channel * 0x400
        cpu.mem_write(table + 0x348 + (1-channel)*8, struct.pack("<Q", device))
        paired = 0x109000 + channel * 0x400
        serials[channel] = convert(paired_records[channel], paired)
        sample = next(state for side, _, _, state in fixtures if side == channel)
        flags, = struct.unpack_from("<I", sample, 120+100)
        pos = 120 + 128 + 80 + 14*channel
        if serials[channel] != sample[pos:pos+14]:
            raise ValueError("Paired serial differs from current receiver")
        select(paired, 0x9ffc8, 3, b"Creating RemoteConstellationTrackedDevice")
        for bits in (0, 0x400, 0x600):
            cpu.mem_write(scratch+0x128, struct.pack("<Q", flags | bits))
            if bits:
                select(scratch, 0xa0210, 3, b"Creating RemoteSelftrackedDevice")
            else:
                select(scratch, 0xa0588, 4,
                       b"Controller capabilities must include one of {Selftracked, Constellation}")
        # A disconnected identity must not pass the live list lookup.
        run(0xa44e4, 0xa452c, {1: paired, 8: paired+792, 27: int.from_bytes(key, "little")})
        # Exercise the real per-hand lookup, including the serial and battery
        # fields, with both controllers independently online.
        if len(live_records[channel]) != 11:
            raise ValueError("Missing battery range")
        for level, info in enumerate(live_records[channel]):
            if convert(info, paired) != serials[channel]:
                raise ValueError("Serial changed on wake")
            lookup = {1: paired, 8: paired+792, 27: int.from_bytes(key, "little")}
            run(0xa44e4, 0xa4510, lookup)
            run(0xa44e4, 0xa452c, {**lookup, 27: lookup[27] ^ 1})
            cpu.mem_write(remote+0x1e0, b"\xff"*4)
            run(0xcf188, 0xcf1c4, {19: remote, 20: paired})
            if cpu.mem_read(remote+0x1e0, 4) != struct.pack("<I", level*10):
                raise ValueError("Wrong controller battery in CMS")
        run(0xeb158, 0xeb170, {0: device, 1: paired})
        run(0xeb188, 0xeb194, {19: device, 21: paired})
        run(0xaed0, stop, {})
        hand = reg(0)
        run(0xeb198, 0xeb19c, {19: device})
        if (cpu.mem_read(device+8, 16) != struct.pack("<Q", flags | 0x200) + key or
                cpu.mem_read(device+0x30, 8) != struct.pack("<II", jedi, hand)):
            raise ValueError("Tracker constructor disagrees with CMS identity")
        run(0xb010, stop, {0: hand, 8: sdk})
        name = bytes(cpu.mem_read(sdk+1, cpu.mem_read(sdk, 1)[0] >> 1))
        if hand != channel+1 or name != (b"Left", b"Right")[channel]:
            raise ValueError("Unexpected tracking hand")
        handedness[channel] = hand
        run(0xb09c, stop, {0: jedi, 1: int.from_bytes(key, "little")})
        if cpu.reg_read(UC_ARM64_REG_X0) != 6000:
            raise ValueError("Unexpected JEDI model identifier")
        if cpu.mem_read(device+0x8c, 1) != bytes(1):
            raise ValueError("A new controller already has the streaming bit set")

    if (not tracker.startswith(b"dataStreamingEnabled_\0", 0x408d0) or
            not tracker.startswith(b"(publicDeviceType_ != Sensors::ControllerType::Coulee) && "
                                   b"(status->serialNum).empty()\0", 0x4375e)):
        raise ValueError("Unexpected controller start conditions")
    # Stop before external calls. Native short-string lengths include a tag bit.
    for entry, rejected, accepted in ((0xe7518, 0xe79dc, 0xe7550), (0xe8534, 0xe85d0, 0xe8554)):
        for channel in identity:
            device = devices + channel * 0x400
            # Supply the CMS string using the local libc++ short-string layout.
            serial = serials[channel]
            if len(serial) != 14 or not all(serial[:13]) or serial[-1]:
                raise ValueError("Missing S1154 serial fixture")
            cpu.mem_write(status+0x38, bytes(24))
            run(entry, rejected, {0: device, 2: status})
            cpu.mem_write(status+0x38, bytes([13*2]) + serial)
            run(entry, accepted, {0: device, 2: status})

    # Replay the JEDI call sites with the original wrapper vtable. Stop at
    # the HIDL call. Only the normal-return continuation is modeled here,
    # not a successful activation of a controller or a calibration result.
    transport_path = "/lib64/vendor.oculus.hardware.sensors@1.0.so"
    transport = sources.read(PRO, "system_ext", transport_path)
    if transport != sources.read(Q2, "system_ext", transport_path):
        raise ValueError("Review the two controller streaming transports")
    client, proxy, methods, dispatch = 0x108200, 0x108300, 0x108400, 0x108500
    cpu.mem_write(client, struct.pack("<QQ", methods, proxy))
    cpu.mem_write(proxy, struct.pack("<Q", dispatch))
    cpu.mem_write(methods, wrapper[0xb92b8:0xb92b8+40])
    if struct.unpack_from("<2Q", wrapper, 0xb92d0) != (0x6c470, 0x6c5f8):
        raise ValueError("Review the v74 streaming wrapper")
    for size_at, call_at, slot in ((0xe1ccc, 0xe1d18, 0x78), (0xe1e1c, 0xe1e68, 0x80)):
        # mov w1, #8 for Parcel::readBuffer, ldr x9, [x8, #slot]
        if (struct.unpack_from("<I", transport, size_at)[0] != 0x52800101 or
                struct.unpack_from("<I", transport, call_at)[0] != 0xf9400109 | ((slot//8) << 10)):
            raise ValueError("Unexpected HIDL controller address or dispatch")
        cpu.mem_write(dispatch+slot, struct.pack("<Q", stop+slot))

    def stream_request(channel, enabled):
        device = devices + channel*0x400
        other = devices + (1-channel)*0x400
        previous = cpu.mem_read(other+0x8c, 1)
        entry, reference, slot, resume = ((0xe7884, 0x6c4b8, 0x78, 0xe7898) if enabled else
                                          (0xe7aec, 0x6c640, 0x80, 0xe7b00))
        run(entry, reference, {19: device, 20: client})
        # Skip only the wrapper's incStrong call and preserve its stack.
        cpu.emu_start(reference+4, stop+slot, count=16)
        if (cpu.reg_read(UC_ARM64_REG_PC) != stop+slot or reg(0) != proxy or
                cpu.mem_read(reg(1), 8) != identity[channel]):
            raise ValueError("JEDI streaming request sent to wrong hand or method")
        run(resume, 0xe78a0 if enabled else 0xe7b04, {19: device})
        if cpu.mem_read(device+0x8c, 1) != bytes([enabled]) or cpu.mem_read(other+0x8c, 1) != previous:
            raise ValueError("Unexpected per-device streaming transition")

    for channel in identity:
        device = devices + channel*0x400
        stream_request(channel, True)
        for entry, duplicate in ((0xe7518, 0xe79b4), (0xe8534, 0xe85a8)):
            run(entry, duplicate, {0: device, 2: status})

    for channel in identity:
        device = devices + channel * 0x400
        cpu.mem_write(callback, identity[channel])
        stream_request(channel, False)
        run(0xafee0, 0xafeb4, {22: table, 23: callback})
        stream_request(channel, True)
        cpu.mem_write(callback, bytes(8))
        run(0xafee0, 0xb006c, {22: table, 23: callback})

    from vrx_hand_imu import alignment_diagnostic, compare_imu

    imu = compare_imu(cpu, run, reg, wrapper, tracker, identity, table, devices, stop, imu_wire, stream_request)
    imu["alignment_diagnostic"] = alignment_diagnostic(sources)

    for channel, raw, (keys, grip, trigger), _ in fixtures:
        # The stock conversion advances the span cursor in place.
        cpu.mem_write(start, struct.pack("<3Q", wire, wire+80, wire))
        cpu.mem_write(end, struct.pack("<3Q", wire, wire+80, wire+80))
        cpu.mem_write(wire, raw)
        cpu.mem_write(callback, bytes(800))
        run(0x74274, stop, {0: start, 1: end, 2: callback})
        # Invert the reader with the real Quest 2 sensors service serializer.
        # Its last four bytes are padding, not part of the callback.
        cpu.mem_write(0x10f008, bytes(80))
        run(0xd8698, 0xd86d4, {1: callback})
        if cpu.mem_read(0x10f008, 76) != raw[:76]:
            raise ValueError("Controller producer disagrees with wire record")
        if cpu.mem_read(callback, 40) != raw[:40] or cpu.mem_read(callback+768, 8) != struct.pack("<Q", 1):
            raise ValueError("Controller callback metadata or size mismatch")
        # Run the switch and pressure branch reached by trackingservice at
        # 0xaff50. Leave the previous mask high to catch stale bits.
        run(0xafee0, 0xaff50, {22: table, 23: callback})
        device = cpu.reg_read(UC_ARM64_REG_X0)
        if device != devices + channel * 0x400 or cpu.reg_read(UC_ARM64_REG_X0+1) != callback:
            raise ValueError("Quest routed input to wrong device")
        cpu.mem_write(device+0x100, struct.pack("<I", 0x3ffcf))
        run(0xeba28, 0xebae8, {19: device, 20: callback})
        expected = 0
        if keys & 1:
            expected |= names["Home" if channel else "Back"]
        if keys & 2:
            expected |= names["Button1" if channel else "Button0"]
        if keys & 4:
            expected |= names["Button0" if channel else "Button1"]
        if keys & 8:
            expected |= 8  # stick press, not named in the remote event table
        if trigger:
            expected |= names["Trigger"]
        if grip:
            expected |= names["GripTrigger"]
        if cpu.mem_read(device+0x100, 4) != struct.pack("<I", expected):
            raise ValueError(f"Quest button mismatch: channel {channel}, keys {keys}, grip {grip}, trigger {trigger}")
        # Independently execute transformControllerButtonData, called at 0xb000c.
        cpu.mem_write(sdk, bytes(168))
        run(0x2361c, stop, {0: callback, 8: sdk})
        if (cpu.mem_read(sdk+88, 8) != struct.pack("<ff", trigger/10, grip/10)
                or cpu.mem_read(sdk+96, 8) != raw[60:68]
                or cpu.mem_read(sdk+24, 8) != struct.pack("<Q", bool(trigger))
                or cpu.mem_read(sdk+80, 8) != struct.pack("<Q", bool(grip))
                or any(cpu.mem_read(sdk+72, 8))):
            raise ValueError("Incorrect SDK trigger, grip, stick or touch state")
    if not fixtures or {f[0] for f in fixtures} != {0, 1}:
        raise ValueError("Missing hand fixtures")
    return imu, {"records": len(fixtures), "serializer": Q2, "trackingservice": Q2,
            "tracker_hand_by_channel": [handedness[0], handedness[1]],
            "factory_calibration_request": calibration,
            "stream_control": {"address_bytes": 8, "enable_slot": 120, "disable_slot": 128,
                               "independent_hands": True, "normal_return_modeled": True,
                               "binder_called": False, "radio_activation_verified": False},
            "reference_type": "JEDI", "reference_model": 6000,
            "paired_wire_bytes": 784, "paired_callback_bytes": 792, "serial_source": "S1154 SN reply",
            "selected_backend": "RemoteConstellationTrackedDevice", "disconnected_skipped": True,
            "live_lookup_by_address": True, "cms_battery_levels_per_side": 11,
            "capabilities_by_channel": [struct.unpack_from("<I", info, 0x128)[0] for info in paired_records],
            "metadata": "test tags only", "tracker_identity_gate": True,
            "inactive_skipped": True, "empty_serial_rejected_on_checked_paths": True,
            "input_pressure_offsets": {"squeeze": 68, "trigger": 72},
            "sdk_pressure_offsets": {"squeeze": 92, "trigger": 88},
            "device_verified": False, "animation_verified": False}
