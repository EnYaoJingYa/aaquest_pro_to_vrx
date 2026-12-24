"""Exercise the board writer with the pinned Android FMQ implementation in memory."""
from __future__ import annotations

import ctypes
import errno
import hashlib
import io
import os
import re
from pathlib import Path
import struct
import subprocess
import zipfile

from ext4 import Volume
from vrx_board_tree import command_wiring, wiring_header
from vrx_discovery import stock_requests
from vrx_android_libs import bionic
from vrx_guest import File, Guest, PAGE
from vrx_hidl import check_dispatch, headers
from vrx_native import CLIENT, NORDIC_ABI, PRODUCER, SOURCE, ndk, stock_imu_reference
from vrx_pair_filter import inspect_pair_filter, stock_pair_requests
from vrx_sources import BOARD, PRO, Sources, factory

# Linux arm64 flags, independent of the Windows host.
O_CLOEXEC, O_NOFOLLOW = 0o2000000, 0o100000
PROGRAM = "/vendor/bin/vrx-button-probe"

TRANSPORT = "vendor.oculus.hardware.sensors@1.0.so"
# BnHwControllerProvider virtual loads in the pinned Quest v74 transport.
PROVIDER_METHODS = (
    ("getPairedControllers", 0xc63c8),
    ("setWirelessFreqBlocklist", 0xc6530),
    ("getWirelessFreqBlocklist", 0xc66ec),
    ("clearWirelessFreqBlocklist", 0xc682c),
    ("setWirelessFreqBlocklists", 0xc69d0),
    ("getWirelessFreqBlocklists", 0xc6b8c),
    ("clearWirelessFreqBlocklists", 0xc6ccc),
    ("setMaxHostTxPower", 0xc6e4c),
    ("getHostInfo", 0xc700c),
    ("allowDevice", 0xc7174),
    ("getManagementClient", 0xc72e0),
    ("getStreamingClient", 0xc757c),
    ("prepareStateStream", 0xc794c),
    ("prepareCurlStream", 0xc7c40),
    ("prepareImuStream", 0xc7f34),
    ("prepareInputStream", 0xc8228),
    ("preparePrecisionPadStream", 0xc851c),
    ("prepareMultiTouchStream", 0xc8810),
    ("prepareStylusStream", 0xc8b04),
    ("prepareStatsStream", 0xc8df8),
    ("preparePoseStream", 0xc90ec),
    ("prepareInputADCStream", 0xc93e0),
    ("prepareCollisionEventStream", 0xc96d4),
    ("prepareAlertsStream", 0xc99c8),
    ("prepareHidInputStream", 0xc9cbc),
)

MANAGEMENT_METHODS = (
    ("dispose", 0xeafdc),
    ("getAdvertisingControllers", 0xbb2d4),
    ("enterDMM", 0xbb43c),
    ("exitDMM", 0xbb5c8),
    ("pairController", 0xbb754),
    ("unpairController", 0xbb8e0),
    ("updateFirmware", 0xbbc04),
)

# Inherited IDisposable, followed by IControllerStreamingClient.
STREAMING_METHODS = (
    ("dispose", 0xeafdc),
    ("getCalibrationData", 0xe1bc8),
    ("enable", 0xe1d18),
    ("disable", 0xe1e68),
    ("controlInputADCStreaming", 0xe1fd4),
    ("setLedOntime", 0xe2184),
    ("setLedConfig", 0xe2314),
    ("getLedConfig", 0xe24f8),
    ("setTransmitPowerBoost", 0xe2658),
    ("setSimpleHaptics", 0xe2808),
    ("setMultiSimpleHaptics", 0xe29c0),
    ("setBufferedHaptics", 0xe2bf4),
    ("appendBufferedHaptics", 0xe2df8),
    ("appendPCMHaptics", 0xe2fe0),
    ("setForceFeedbackProfile", 0xe31ac),
    ("setThumbstickMaxADCRange", 0xe3364),
    ("getThumbstickMaxADCRange", 0xe3548),
    ("resetThumbstickMaxADCRange", 0xe36b4),
    ("setThumbstickDeadzone", 0xe3864),
    ("getThumbstickDeadzone", 0xe3a48),
    ("resetThumbstickDeadzone", 0xe3bb4),
    ("sleepController", 0xe3d44),
    ("wakeController", 0xe3ed4),
)


def haptic_evidence(sources: Sources) -> dict:
    """Verify the S1154 test images encode both hands and a 100 ms envelope."""
    service = sources.read(BOARD, "vendor", "/bin/controller_service_test")
    fragment = sources.read(BOARD, "vendor", "/bin/controller_test_fragment")
    if (struct.unpack_from("<I", service, 0x302c)[0] != 0xf9405f89 or
            struct.unpack_from("<I", service, 0x3030)[0] != 0x529fe1c1 or
            struct.unpack_from("<I", service, 0x3038)[0] != 0x72b04001):
        raise ValueError("S1154 haptic service-test reference changed")
    if (struct.unpack_from("<I", fragment, 0x14b34)[0] != 0x529fe188 or
            struct.unpack_from("<I", fragment, 0x14b40)[0] != 0x72b04008 or
            struct.unpack_from("<I", fragment, 0x14b4c)[0] != 0x3200010a or
            struct.unpack_from("<I", fragment, 0x14b50)[0] != 0x321f0108):
        raise ValueError("S1154 haptic fragment reference changed")
    return {
        "left_full_100ms": "0x8200ff0d",
        "right_full_100ms": "0x8200ff0e",
        "duration_quantum_ms": 100,
        "maximum_duration_ms": 3100,
        "simple_pulse_ms": 100,
        "supported": ["setSimpleHaptics", "setBufferedHaptics"],
        "unsupported": ["setMultiSimpleHaptics", "appendBufferedHaptics",
                        "appendPCMHaptics", "setForceFeedbackProfile"],
        "buffered_waveform_replayed": False,
        "reference": ["/vendor/bin/controller_service_test",
                      "/vendor/bin/controller_test_fragment"],
        "stop_on_disable": True,
        "stop_on_dispose": True,
        "stop_on_receiver_pause": True,
        "hardware_motor_verified": False,
        "hardware_stop_verified": False,
    }


def stream_configs(sources: Sources) -> tuple[bytes, dict]:
    """Run the pinned v74 wrapper from preparation through virtual dispatch."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import (UC_ARM64_REG_X0, UC_ARM64_REG_X29, UC_ARM64_REG_SP,
                                     UC_ARM64_REG_PC, UC_ARM64_REG_TPIDR_EL0)
    from vrx_sensor_start import called_import, imports
    from vrx_sources import Q2

    wrapper = "/lib64/libvrsensors-hidlwrapper.so"
    code = sources.read(PRO, "system_ext", wrapper)
    if code != sources.read(Q2, "system_ext", wrapper):
        raise ValueError("Review Quest 2 controller stream preparation")
    symbols = dict(imports(code))
    hal = sources.read(PRO, "odm", "/lib64/vendor.oculus.hardware.sensors@1.0.so")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x6e000, 0x6000)
    cpu.mem_write(0x6e000, code[0x6e000:0x74000])
    obj, fn, service, table, stack = 0x100000, 0x100200, 0x100300, 0x100400, 0x100800
    cpu.mem_map(obj, 4096)
    cpu.reg_write(UC_ARM64_REG_TPIDR_EL0, obj+0x900)

    def run(start, end):
        cpu.emu_start(start, end, count=40)
        if cpu.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError(f"Unexpected v74 stream path at {start:#x}")

    def reg(i):
        return cpu.reg_read(UC_ARM64_REG_X0+i)

    def ptr(address, value):
        cpu.mem_write(address, struct.pack("<Q", value))

    wire = bytearray()
    slots = {}
    # Distinct marker masks, in the order the guest opens its three streams.
    for name, start, invoke, member, wake, server, mask in (
            ("input", 0x733fc, 0x7326c, 0x3dc30, 0x736a8, 0xc8228, 4),
            ("imu", 0x713f4, 0x71264, 0x3db60, 0x716d8, 0xc7f34, 16),
            ("state", 0x6e66c, 0x6e4dc, 0x3dc00, 0x6e924, 0xc794c, 8)):
        opcode, = struct.unpack_from("<I", hal, server)
        slot = ((opcode >> 10) & 4095)*8
        if (opcode & 0xffc003ff != 0xf9400109 or struct.unpack_from("<2Q", code, member) != (slot, 1)
                or "hidl_handleC1" not in called_import(code, symbols, start+0x4c)
                or "EventFlag4wake" not in called_import(code, symbols, wake)):
            raise ValueError("Unexpected v74 client/server dispatch: " + name)
        cpu.mem_write(obj, bytes(4096))
        cpu.reg_write(UC_ARM64_REG_SP, stack)
        cpu.reg_write(UC_ARM64_REG_X29, stack+0x50)
        for i, value in enumerate((obj, obj+0x500, obj+0x600, mask << 8, mask)):
            cpu.reg_write(UC_ARM64_REG_X0+i, value)
        ptr(obj+0x40, fn)
        ptr(obj+0x80, obj+0x700)
        ptr(fn, fn+0x40)
        ptr(fn+0x70, invoke)
        ptr(fn+8, service)
        cpu.mem_write(fn+16, code[member:member+16])
        ptr(service, table)
        ptr(table+slot, obj+0xa00)
        run(start+0x18, start+0x4c)
        if (reg(0), reg(1)) != (stack+0x30, obj+0x500):
            raise ValueError("Unexpected event handle source")
        # Native handle copying happens inside the Android guest. Here only
        # execute the config stores and forwarding of the four arguments.
        run(start+0x50, obj+0xa00)
        if [reg(i) for i in (0, 1, 2, 3, 8)] != [service, obj+0x700, obj+0xb8, stack+0x30, stack]:
            raise ValueError("Unexpected FMQ preparation arguments")
        fields = bytes(cpu.mem_read(reg(3)+16, 8))
        cpu.reg_write(UC_ARM64_REG_X0+20, obj)
        run(wake-8, wake)
        if reg(0) != obj+0x600 or struct.unpack("<II", fields) != (reg(1), mask) or reg(1) != mask << 8:
            raise ValueError("Unexpected client wake field")
        slots[name] = slot
        wire += fields
    return bytes(wire), slots


class QueueGuest(Guest):
    """Share separate state, input and notification pages between guest descriptors."""

    def __init__(self, files: dict[str, bytes], samples: bytes, replies: tuple,
                 command: bytes, producer: bytes, board: dict):
        super().__init__(files, PROGRAM)
        self.port = command[0x159d:command.index(0, 0x159d)].decode("ascii")
        self.board = board
        if self.port != board["directory"] + "/jsrequest":
            raise ValueError("Command and DTBO path disagree")
        self.wiring_cases = []
        self.port_opens = 0
        self.locked = None
        self.requests = 0
        words = stock_requests(command)
        states, empty, (_, left, right), serials, pairing = replies
        # Interleave reads and the exact command words produced by the original
        # library. The final write is intentionally short and never repeated.
        self.transactions = [
            states[0], empty, words[1], empty, states[3], words[4], right, words[16],
            serials[1], words[2], left, words[8], serials[0],
            empty, words[1], states[3], words[2], empty, right, left,
            empty, words[1], states[2], empty, words[1], states[0],
        ]
        both = [empty, words[1], states[3], words[2], left, words[8],
                serials[0], words[4], right, words[16], serials[1]]
        # On cold start, exercise an empty radio, a stop in the middle of
        # reading both identities and an expired query with no response.
        self.transactions.extend([empty, words[1], states[0]] + both + [empty, words[1]])
        self.transactions.extend(both * 3)  # creation and two resumes
        for side, address in enumerate((left, right)):
            self.transactions.extend([empty, words[1], states[1 << side], words[2 << side],
                                      address, words[8 << side], serials[side]])
        self.transactions.extend([empty, words[1], states[0]])
        self.transactions.extend(both * 2)
        self.transactions.extend([empty, words[1], states[2], words[4], right, words[16], serials[1]] * 4)
        # No hardware commands. Request and ACK bytes come from replaying
        # the pinned S1154 library and kernel with synthetic radio replies.
        def query(mask, channel):
            row = [empty, words[1], states[mask]]
            if mask & (1 << channel):
                row.extend([words[2 << channel], (left, right)[channel], words[8 << channel], serials[channel]])
            return row

        def control(op, side, *before_ack):
            request, ack = pairing[op, side]
            return [empty, request, *before_ack, ack]

        idle = query(0, 0)
        self.transactions.extend(idle)
        for side, previous in ((1, 0), (0, 2)):
            old = query(previous, side)
            new = query(previous | 1 << side, side)
            self.transactions.extend(old + control(3, side) + old + new + control(25, side) + new + new)
        for side, previous in ((0, 3), (1, 2)):
            self.transactions.extend(query(previous, side) + control(4, side) + query(previous ^ (1 << side), side))
        self.transactions.extend(idle + idle + idle + control(3, 1, empty) + control(25, 1) + idle)
        self.transactions.extend(idle + control(3, 0) + control(25, 0) + idle)
        self.transactions.extend(idle + idle + control(3, 0, pairing[4, 0][1]) + control(25, 0) + idle)
        # A complete foreground remote request and removal. Disallowed,
        # abandoned and expired actions before this point must produce no IO.
        bound_right = query(2, 1)
        self.transactions.extend(idle + idle + control(3, 1) + bound_right + control(25, 1) +
                                 bound_right + bound_right + bound_right + control(4, 1) + idle)
        self.transactions.extend(idle + control(3, 1, *([empty] * 24)) + control(25, 1) + idle)
        self.stop_words = {81: pairing[4, 1][0], 83: words[4], 84: pairing[3, 1][0]}
        self.last_word = None
        self.doorbells = {}
        self.interrupted = self.removing_at_stop = False
        self.control_wakes = 0
        self.inventory_waits = []
        self.empty_scans = 0
        self.startup_ns = 1_000_000_000
        self.resume_queries = 0
        self.loop_posts = []
        self.loop_mode = None
        self.fd[90] = File("/dev/nordic-ring", struct.pack("<ii", -1, -1) + bytes(512000))
        self.binder_initialized = False
        self.radio_base = None
        self.ring_updates = []
        self.store_packet = stock_imu_reference(producer)[1]
        self.pages = []
        self.wakes = 0
        self.state_wakes = 0
        self.imu_wakes = 0
        self.catalog = []
        self.pair_receipts = []
        self.calibrations = []
        for fd, name in ((3, "queue"), (4, "notification"), (6, "state"), (7, "imu"),
                         (91, "stream-input"), (92, "stream-imu"), (93, "stream-state"),
                         (94, "stream-event")):
            file = File("/dev/" + name, bytearray(PAGE), flags=2)
            self.fd[fd] = file
            self.pages.append((file, ctypes.create_string_buffer(2 * PAGE)))
        self.fd[5] = File("/samples", samples)

    def mmap(self, addr, length, prot, flags, fd, offset):
        for file, page in self.pages:
            if self.fd.get(fd) is file:
                if addr or offset or not 0 < length <= PAGE or flags != 1 or prot & ~3:
                    raise ValueError("Unexpected FMQ mapping")
                self.cursor -= 2 * PAGE
                ptr = (ctypes.addressof(page) + PAGE - 1) & -PAGE
                self.u.mem_map_ptr(self.cursor, PAGE, prot, ptr)
                self.maps[self.cursor] = (PAGE, file.path, 0)
                return self.cursor
        mapped = super().mmap(addr, length, prot, flags, fd, offset)
        if self.fd.get(fd) is self.fd[90]:
            if prot != 1 or flags != 1 or offset or length != 512008 or self.radio_base is not None:
                raise ValueError("Unexpected Nordic ring mapping")
            self.radio_base = mapped
        return mapped

    def poll_receiver(self, pollfd, timeout):
        """Advance the two factory rings only at the loop's wait boundary."""
        fd, events, _ = struct.unpack("<iHH", self.u.mem_read(pollfd, 8))
        sec, ns = struct.unpack("<qq", self.u.mem_read(timeout, 16))
        step = self.loop_step
        mode = self.loop_mode
        immediate = step == 0 or (mode == 1 and step == 4) or (mode == 5 and step == 2)
        interval = 5_000_000 if mode == 5 else 1_000_000
        if fd != 89 or events != 1 or sec or ns != (0 if immediate else interval):
            raise ValueError(f"Unexpected receiver wait {mode}/{step}: {fd}, {events}, {sec}, {ns}")
        self.loop_step += 1

        def post(channel, ms):
            packet = bytearray(26)
            packet[0] = 0 if channel else 255
            packet[20:] = bytes((0x12, 0x95, 0x60, 0x0c, 0x40, 0x15))
            stamp = self.loop_epoch + ms * 1000000
            old = bytes(self.u.mem_read(self.radio_base, 512008))
            ring, _ = self.store_packet(bytes(packet), stamp, old)
            self.u.mem_write(self.radio_base, ring)
            self.loop_posts[mode][channel] += 1

        if step == 0 and mode:
            return 0
        if mode == 1:
            if step == 1:
                post(0, -1)  # buffered before the receiver started
                post(0, 2)
                post(1, 1)
                self.loop_now += 3000000
                return 0
            if step == 2:
                self.u.mem_write(self.radio_base, struct.pack("<i", -1))
                post(1, 4)
                self.loop_now += 2000000
                return 0
            if step == 3:
                post(0, 6)
                for ms in range(6, 41):
                    post(1, ms)
                self.loop_now += 34000000
                return 0
            if step == 4:
                # Backlog drain reaches one packet newer than the clock.
                return 0
            if step == 5:
                self.loop_now += 2000000
                return 0
        elif mode == 2:
            if step == 1:
                post(1, 2)
                self.loop_now += 3000000
                return 0
            if step == 2:
                self.suspend_ns = 90000000000
                return 0
            raise ValueError("Receiver consumed a batch across a suspend")
        elif mode == 5 and step == 1:
            self.suspend_ns += 30_000_000_000
            return 0
        elif mode == 5 and step == 2:
            if self.resume_queries != 3:
                raise ValueError("Receiver resumed without reading both bonds and the right identity")
            self.loop_epoch = self.loop_now + self.suspend_ns
            return 0
        elif (mode == 3 and step == 1) or (mode == 5 and step == 3):
            post(1, 1)
            self.loop_now += 2000000
            return 0
        self.u.mem_write(pollfd+6, struct.pack("<H", 1))
        return 1

    def poll_owner(self, ptr, timeout):
        fd, events, _, notify, flags, _ = struct.unpack("<iHHiHH", self.u.mem_read(ptr, 16))
        if events != 1 or flags != 1 or notify not in self.doorbells:
            raise ValueError("Unexpected receiver notification descriptor")
        if fd == 89:
            # Check stop before the first batch, even if both descriptors fire.
            rc = self.poll_receiver(ptr, timeout)
            if self.doorbells[notify]:
                self.u.mem_write(ptr + 14, struct.pack("<H", 1))
                rc += 1
            return rc
        if fd not in (-1, 80, 82) and fd not in self.stop_words:
            raise ValueError("Unexpected control wait")
        if not self.interrupted:
            self.interrupted = True
            return -errno.EINTR
        if fd == 80 or (timeout and fd in self.stop_words and self.last_word == self.stop_words[fd]):
            self.removing_at_stop |= fd == 81
            self.u.mem_write(ptr + 6, struct.pack("<H", 1))
            return 1
        if self.doorbells[notify]:
            self.control_wakes += 1
            self.u.mem_write(ptr + 14, struct.pack("<H", 1))
            return 1
        if not timeout:
            if fd != 82:
                raise ValueError("Lost control wake or premature stop")
            self.u.mem_write(ptr + 6, struct.pack("<H", 16))
            return 1
        if struct.unpack("<qq", self.u.mem_read(timeout, 16)) != (0, 100000000):
            raise ValueError("Unexpected command interval")
        self.loop_now += 100000000
        return 0

    def check_wiring(self, number, a, b, c, d):
        case = self.wiring_cases[-1]
        root = self.board["directory"]
        node = root + "/of_node"
        path = self.path(a, b)
        if number == 78 and path == node:
            target = "/soc/spi@894000/nordic@0" if case == 1 else self.board["node"]
            link = ("../../../../../../../firmware/devicetree/base" + target).encode()[:d]
            self.u.mem_write(c, link)
            return len(link)
        if number == 79 and path == root + "/jsmem":
            if case == 6:
                return -errno.ENOENT
            self.stat(File(path, b""), c)
            return 0
        if number != 56:
            raise ValueError("Unexpected board syscall")
        if path == self.port:
            if case != 7 or c & 3 != 2 or not c & O_CLOEXEC or not c & O_NOFOLLOW:
                raise ValueError("Unverified receiver reached the command port")
            self.port_opens += 1
            entry = File(path, b"", flags=c)
        else:
            if c & 3 or not c & O_CLOEXEC:
                raise ValueError("Board properties must be opened read-only")
            props = {
                node + "/compatible": b"other,spi\0" if case == 2 else b"nordic,spicontroller\0",
                node + "/reg": struct.pack(">I", self.board["chip_select"]) + (b"x" if case == 3 else b""),
                node + "/spi-max-frequency": struct.pack(">I", self.board["max_hz"]),
                node + "/nordic,irq-gpio": struct.pack(">III", 1, 64 if case == 4 else self.board["irq_gpio"],
                                                        self.board["irq_flags"])[:8 if case == 5 else 12],
            }
            if path == root and case == 0:
                return -errno.ENOENT
            if path in (root, node):
                entry = File(path, b"", flags=c, mode=0o40755)
            elif path in props:
                entry = File(path, props[path], flags=c)
            else:
                raise ValueError("Unexpected SPI access " + path)
        fd = next(i for i in range(9, 69) if i not in self.fd)
        self.fd[fd] = entry
        return fd

    def syscall(self, number, a, b, c, d, e, f):
        if number == 73 and not a and not b and c:
            if struct.unpack("<qq", self.u.mem_read(c, 16)) != (0, 10_000_000):
                raise ValueError("Unexpected CMS scan interval")
            self.empty_scans += 1
            return 0
        if number == 215 and a == self.radio_base and b == 512008:
            self.radio_base = None
        if number == 113 and a == 1 and self.loop_mode is None and self.inventory_waits:
            self.u.mem_write(b, struct.pack("<QQ", *divmod(self.startup_ns, 10**9)))
            return 0
        if number == 73 and b == 1 and self.loop_mode is None:
            stop, events, _ = struct.unpack("<iHH", self.u.mem_read(a, 8))
            delay = struct.unpack("<qq", self.u.mem_read(c, 16))
            if events != 1 or stop not in (-1, 65, 66, 67, 86, 87, 88) or delay[0] or delay[1] not in (0, 10_000_000):
                raise ValueError("Unexpected initial inventory wait")
            self.inventory_waits.append((stop, delay[1]))
            self.startup_ns += 1_000_000_000 if stop == 67 and delay[1] else delay[1]
            if stop == 86 or (stop == 66 and delay[1]):
                self.u.mem_write(a+6, struct.pack("<H", 1))
                return 1
            if stop == 87:
                return -errno.EBADF
            return 0
        if number == 64 and a == 69 and c == 4:
            case, = struct.unpack("<I", self.u.mem_read(b, c))
            if case != len(self.wiring_cases) or case > 7:
                raise ValueError("Unexpected SPI test sequence")
            self.wiring_cases.append(case)
            return c
        if number in (56, 78, 79) and self.path(a, b).startswith("/sys/devices/platform/soc/"):
            return self.check_wiring(number, a, b, c, d)
        if number == 19 and not a and b == O_CLOEXEC | 0o4000:  # eventfd2
            fd = next(i for i in range(70, 80) if i not in self.fd)
            self.fd[fd] = File("anon_inode:[eventfd]", b"", flags=b)
            self.doorbells[fd] = 0
            return fd
        if a in self.doorbells:
            if number == 57:
                del self.doorbells[a]
            elif number == 64 and c == 8 and bytes(self.u.mem_read(b, c)) == struct.pack("<Q", 1):
                self.doorbells[a] += 1
                return c
            elif number == 63 and c == 8:
                if not self.doorbells[a]:
                    return -errno.EAGAIN
                self.u.mem_write(b, struct.pack("<Q", self.doorbells[a]))
                self.doorbells[a] = 0
                return c
        if number == 64 and a == 89 and c == 4:
            mode, = struct.unpack("<I", self.u.mem_read(b, 4))
            if mode != len(self.loop_posts) or mode > 5:
                raise ValueError("Unexpected receiver scenario")
            self.loop_posts.append([0, 0])
            self.loop_step, self.loop_mode = 0, mode
            self.loop_now = (10 + min(mode, 3)) * 1_000_000_000 + max(0, mode - 3) * 100_000_000
            if mode < 3:
                self.suspend_ns = 0
            self.loop_epoch = self.loop_now + self.suspend_ns
            return c
        if self.loop_mode == 5 and number == 73 and b == 1:
            stop, events, _ = struct.unpack("<iHH", self.u.mem_read(a, 8))
            delay = struct.unpack("<qq", self.u.mem_read(c, 16))
            if stop != 89 or events != 1 or delay not in ((0, 0), (0, 10_000_000)):
                raise ValueError("Unexpected resume inventory wait")
            if delay[1]:
                self.loop_now += delay[1]
                self.resume_queries += 1
            return 0
        if self.loop_mode is not None and number == 73 and b == 2:
            return self.poll_owner(a, c)
        if self.loop_mode is not None and number == 113 and a in (1, 7):
            current = self.loop_now + (self.suspend_ns if a == 7 else 0)
            self.u.mem_write(b, struct.pack("<QQ", *divmod(current, 10**9)))
            return 0
        # libhidlbase opens its driver even for a local BnHwBase. Model
        # process initialization only. No transaction can leave the guest.
        if number == 56 and self.path(a, b) == "/dev/hwbinder":
            fd = next(i for i in range(9, 97) if i not in self.fd)
            self.fd[fd] = File("/dev/hwbinder", b"", flags=c, mode=0o20666)
            return fd
        if number == 29 and a in self.fd and self.fd[a].path == "/dev/hwbinder":
            if b == 0xc0046209:  # BINDER_VERSION, 64-bit
                self.u.mem_write(c, struct.pack("<i", 8))
                self.binder_initialized = True
                return 0
            if b == 0x40046205:  # BINDER_SET_MAX_THREADS
                return 0
            if b == 0xc0306201:  # BINDER_WRITE_READ
                raise ValueError("Unexpected remote Binder transaction in local probe")
            return -errno.ENOTTY
        if number == 64 and a == 98 and c == 4:
            channel, = struct.unpack("<I", self.u.mem_read(b, 4))
            if self.radio_base is None or channel not in (0, 1):
                raise ValueError("Nordic ring not ready")
            packet = bytearray(26)
            packet[0] = 0 if channel else 255
            packet[20:] = bytes((0x12, 0x95, 0x60, (channel << 5) | 0x0c, 0x52 + channel*2, 0x1b))
            # The initial right-hand fixture has an out-of-range trigger
            # (13). Follow it with a real released value (10), not a clamp.
            if len(self.ring_updates) == 1:
                packet[25] = 0x15
            stamp = (1000, 1500, 1000, 3000, 5000)[len(self.ring_updates)] * 1_000_000
            ring, _ = self.store_packet(bytes(packet), stamp, bytes(self.u.mem_read(self.radio_base, 512008)))
            self.u.mem_write(self.radio_base, ring)
            self.ring_updates.append(channel)
            return c
        if number in (32, 57, 62, 63, 64) and a in self.fd and self.fd[a].path == self.port:
            if number == 32:
                if b != 6 or self.locked is not None:
                    return -errno.EWOULDBLOCK
                self.locked = a
                return 0
            if number == 57:
                if self.locked == a:
                    self.locked = None
                return super().syscall(number, a, b, c, d, e, f)
            if self.locked != a:
                raise ValueError("Unowned identity request")
            if number == 62:
                return super().syscall(number, a, b, c, d, e, f)
            if self.fd[a].pos or not self.transactions:
                raise ValueError("Missing seek or duplicate receiver IO")
            value = self.transactions.pop(0)
            self.fd[a].pos = len(value)
            if number == 63 and c == 40 and len(value) != 9:
                self.u.mem_write(b, value)
                return len(value)
            if number == 64 and c == 9 and self.u.mem_read(b, c) == value:
                self.requests += 1
                self.last_word = value
                return c - 1 if self.requests == 9 else c
            raise ValueError("Receiver request or reply out of sequence")
        if number == 64 and a == 86 and c == 8:
            current, = struct.unpack("<Q", self.u.mem_read(b, c))
            if current < self.loop_now:
                raise ValueError("Pairing clock moved backwards")
            self.loop_now = current
            return c
        if number == 64 and a == 87:
            if c != 48 or len(self.pair_receipts) >= 2:
                raise ValueError("Unexpected pairing receipt")
            self.pair_receipts.append(bytes(self.u.mem_read(b, c)))
            return c
        if number == 64 and a == 96:
            if not 24 <= c < 16384 or len(self.calibrations) >= 2:
                raise ValueError("Unexpected calibration reply")
            self.calibrations.append(bytes(self.u.mem_read(b, c)))
            return c
        if number == 64 and a == 97:
            if c != 16:
                raise ValueError("Unexpected HIDL vector size")
            header = bytes(self.u.mem_read(b, c))
            address, count = struct.unpack_from("<QI", header)
            if count > 2 or (count and not address):
                raise ValueError("Invalid paired controller vector")
            self.catalog.append((header, bytes(self.u.mem_read(address, count*784)) if count else b""))
            return c
        if number == 98 and b == 10 and f == 16 and self.maps.get(a, (0, ""))[1] == "/dev/notification":
            self.imu_wakes += 1
            if self.imu_wakes <= 2:
                return -errno.EINTR
        if number == 98 and b == 10 and f == 8 and self.maps.get(a, (0, ""))[1] == "/dev/notification":
            self.state_wakes += 1
            if self.state_wakes <= 2:
                return -errno.EINTR
        if number == 98 and b == 10 and f == 4 and self.maps.get(a, (0, ""))[1] == "/dev/notification":
            self.wakes += 1
            if self.wakes <= 2:
                return -errno.EINTR
        if number == 23:  # dup
            return super().syscall(25, a, 0, 0, 0, 0, 0)
        return super().syscall(number, a, b, c, d, e, f)


def management_libraries(sources: Sources, files: dict[str, bytes]) -> None:
    """Load the Pro CMS wrapper into the isolated Android probe only."""
    from vrx_abi import needed

    existing = {Path(path).name for path in files}
    pending = ["libvrsensors-hidlwrapper.so"]
    while pending:
        name = pending.pop()
        if name in existing:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_.+@-]+\.so", name):
            raise ValueError("Unexpected v74 controller dependency")
        path = "/lib64/" + name
        ext = name in {"libvrsensors-hidlwrapper.so", "libosutils.so", "libimagebuffer.so", "libeventflaghelper.so"}
        data = sources.read(PRO, "system_ext" if ext else "system", path if ext else "/system" + path)
        files["/system" + path] = data
        existing.add(name)
        pending.extend(needed(data))


def exercise_queue(work: Path, sources: Sources, core: Path, fixtures: list,
                   replies: tuple, command: bytes, calibration_inputs: bytes) -> tuple[dict, bytes, list[bytes]]:
    includes = headers(sources, work)
    files = {"/system/lib64/" + core.name: core.read_bytes()}
    with zipfile.ZipFile(sources.source(factory.APEX)) as apex:
        with io.BufferedReader(io.BytesIO(apex.read("apex_payload.img"))) as image:
            vndk = Volume(image)
            for name in ("libhidlbase", "libutils", "libcutils", "libc++", "libfmq", "libbase",
                         "libprocessgroup", "libhardware", "android.hardware.graphics.common@1.0"):
                with vndk.inode_at("/lib64/" + name + ".so").open() as stream:
                    files["/system/lib64/" + name + ".so"] = stream.read()
    for name in ("liblog", "libvndksupport", "libcgrouprc"):
        path = "/system/lib64/" + name + ".so"
        files[path] = sources.read(PRO, "system", path)
    # Guest LD_LIBRARY_PATH is flat. This validates dependencies and export
    # resolution, not the device's runtime linker namespace or service policy.
    nordic_libs = [CLIENT, "/lib64/vendor.shadowcreator.hardware.nordic@1.0.so", "/lib64/libhidltransport.so"]
    for path in nordic_libs:
        files["/system" + path] = sources.read(BOARD, "vendor", path)
    transport = sources.read(PRO, "odm", "/lib64/" + TRANSPORT)
    files["/system/lib64/" + TRANSPORT] = transport
    for path, digest in NORDIC_ABI.items():
        if hashlib.sha256(sources.read(BOARD, "vendor", path)).hexdigest() != digest:
            raise ValueError("Unsupported S1154 controller ABI: " + path)
    for path, data in files.items():
        (work / Path(path).name).write_bytes(data)
    files.update(bionic(sources))
    # The wrapper needs platform libfmq check/errorWriteLog, libbinder needs
    # the platform RefBase API and libosutils uses the platform fmt exports.
    # Never use these to resolve the vendor-side executable.
    platform = dict(files)
    for name in ("libfmq", "libutils", "libbase", "libhidlbase"):
        path = "/system/lib64/" + name + ".so"
        platform[path] = sources.read(PRO, "system", path)
    management_libraries(sources, platform)
    platform["/system/lib64/" + TRANSPORT] = sources.read(PRO, "system_ext", "/lib64/" + TRANSPORT)
    wrapper = "libvrsensors-hidlwrapper.so"
    (work / wrapper).write_bytes(platform["/system/lib64/" + wrapper])

    binary = work / Path(PROGRAM).name
    cms_binary = work / "vrx-management-probe"
    tools = ndk.SDK / ndk.LLVM / "bin"
    args = [tools / "clang++.exe", "--target=aarch64-linux-android30", "-std=c++20", "-O2",
            "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++", "-nostdlib++",
            "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
            "-Wl,--no-undefined,-z,relro,-z,now,--pack-dyn-relocs=none", *includes, "-L.", "-I", SOURCE]
    board = command_wiring(sources, command)
    (work / "vrx_radio_board.h").write_text(wiring_header(board), encoding="ascii")
    declaration = (SOURCE / "IPairing.hal").read_bytes().replace(b"\r\n", b"\n")
    hash_bytes = hashlib.sha256(declaration).digest()
    (work / "vrx_pair_hash.h").write_text(
        "inline constexpr unsigned char kInterfaceHash[] = {" +
        ", ".join(map(str, hash_bytes)) + "};\n", encoding="ascii")
    args += ["-I", work]
    objects = [SOURCE / "vrx_queue_signal.cpp", SOURCE / "vrx_state_queue.cpp",
               SOURCE / "vrx_controller_catalog.cpp", SOURCE / "vrx_controller_clients.cpp",
               SOURCE / "vrx_hand_imu_queue.cpp", SOURCE / "vrx_identity_port.cpp", SOURCE / "vrx_pairing.cpp",
               SOURCE / "vrx_management.cpp", SOURCE / "vrx_pair_channel.cpp", SOURCE / "vrx_pair_service.cpp",
               SOURCE / "vrx_button_queue.cpp", SOURCE / "vrx_nordic_session.cpp",
               SOURCE / "vrx_shadow_nordic.cpp",
               SOURCE / "vrx_controller_provider.cpp", SOURCE / "vrx_controller_calibration.cpp",
               SOURCE / "vrx_calibration_reply.cpp", SOURCE / "vrx_receiver_loop.cpp",
               SOURCE / "vrx_input_encoder.cpp", SOURCE / "vrx_haptics.cpp"]
    links = ["-l:" + core.name, "-l:vendor.shadowcreator.hardware.nordic@1.0.so",
             "-l:" + TRANSPORT, "-lfmq", "-lhidlbase", "-lutils", "-lcutils", "-lbase",
             "-l:libc++.so", "-llog", "-ldl", "-lm"]
    library = core.with_name("libvrx_controller.so")
    service = core.with_name("vrx-controller")
    from vrx_abi import needed
    import vrx_cms

    client = core.with_name(Path(vrx_cms.CLIENT).name)
    client_data = vrx_cms.build_client(work, sources, includes)
    client.write_bytes(client_data)
    dependencies = needed(client_data)
    platform["/system/lib64/" + client.name] = client_data
    platform["/system/lib64/libc++.so"] = (work / "cms" / "libc++.so").read_bytes()
    for output, inputs in (
        (library, ["-fPIC", "-shared", "-Wl,-soname," + library.name, *objects]),
        (service, ["-fPIE", "-pie", SOURCE / "vrx_controller_service.cpp", library]),
        (binary, ["-fPIE", "-pie", Path(__file__).with_name("vrx_button_probe.cpp"), library, SOURCE / "vrx_pair_client.cpp"]),
        (cms_binary, ["-fPIE", "-pie", "-DQUEST_CMS_CLIENT", Path(__file__).with_name("vrx_button_probe.cpp"),
                      library, client, "-l:" + wrapper]),
    ):
        subprocess.run([*args, *inputs, *links, "-o", output], cwd=work, check=True, timeout=300,
                       env=dict(os.environ, TMP=str(work), TEMP=str(work)))
    service_deps = needed(service.read_bytes())
    if not {library.name, TRANSPORT}.issubset(service_deps) or client.name in service_deps or wrapper in service_deps:
        raise ValueError(f"Unexpected controller service dependencies: {service_deps}")
    service_source = (SOURCE / "vrx_controller_service.cpp").read_text()
    start_call = service_source.find("const int started = api.start();")
    start_required = service_source.find("if (started < 0)", start_call)
    inventory = service_source.find("ShadowInventory inventory;", start_required)
    if not 0 <= start_call < start_required < inventory:
        raise ValueError("INordic start must precede startup inventory")
    if ("waitForInventory(uint32_t(started), stop_fd, &inventory)" not in service_source
            or "waiting for active controller" not in service_source):
        raise ValueError("Controller service must keep one receiver owner while a bound hand wakes")
    session_source = (SOURCE / "vrx_nordic_session.cpp").read_text()
    if ("bound ? kBound : kUnbound,\n                                0u, 1u, {}};"
            not in session_source):
        raise ValueError("Adopted bound identities must be pending=0 and confirmed=1")
    provider_source = (SOURCE / "vrx_controller_provider.cpp").read_text()
    for name, code, width in (
            ("prepareCurlStream", 14, 88),
            ("preparePrecisionPadStream", 17, 64),
            ("prepareMultiTouchStream", 18, 88),
            ("prepareStylusStream", 19, 48),
            ("prepareStatsStream", 20, 56),
            ("preparePoseStream", 21, 152),
            ("prepareInputADCStream", 22, 16),
            ("prepareCollisionEventStream", 23, 56),
            ("prepareAlertsStream", 24, 48),
            ("prepareHidInputStream", 25, 72)):
        position = provider_source.find(name)
        block = provider_source[position:position + 360] if position >= 0 else ""
        if (f', {width}>(' not in block
                or f'"{name}", {code}, queue, token, config' not in block):
            raise ValueError("Missing v74 optional controller stream: " + name)
    shadow_source = (SOURCE / "vrx_shadow_nordic.cpp").read_text()
    if ("serial ? static_cast<int32_t>(side) : (side ? 4 : 2)" not in shadow_source
            or "Nordic_Get_MAC(int32_t(side)" in shadow_source
            or "service->Nordic_Get_MAC(selector" not in shadow_source):
        raise ValueError("Nordic controller MAC must use 2/4; 1 is the host HMAC")
    provider_slots = check_dispatch(tools, library, transport, "ControllerProvider", PROVIDER_METHODS)
    management_slots = check_dispatch(tools, library, transport, "ControllerManagementClient", MANAGEMENT_METHODS)
    streaming_slots = check_dispatch(tools, library, transport, "ControllerStreamingClient", STREAMING_METHODS)
    files["/system/lib64/" + library.name] = library.read_bytes()
    platform["/system/lib64/" + library.name] = library.read_bytes()
    hands = [[state + raw for channel, raw, _, state in fixtures if channel == side] for side in (0, 1)]
    samples = b"".join(left + right for left, right in zip(*hands, strict=True))
    configs, slots = stream_configs(sources)
    requests, foreground = stock_pair_requests(sources)
    producer = sources.read(BOARD, "vendor", PRODUCER)

    def replay(runtime, program):
        runtime[PROGRAM] = program.read_bytes()
        guest = QueueGuest(runtime, samples, replies, command, producer, board)
        guest.fd[85] = File("/pair-requests", requests)
        guest.fd[95] = File("/calibration-inputs", calibration_inputs)
        guest.fd[8] = File("/stream-configs", configs)
        try:
            status = guest.run([])
            if status and b"CANNOT LINK EXECUTABLE" in guest.stderr:
                raise ValueError(f"Android could not link {program.name}: {guest.stderr[-360:]!r}")
            if ("/system/lib64/" + wrapper in guest.opened) != (program == cms_binary):
                raise ValueError("Unexpected stock management wrapper selection")
            if ("/system/lib64/" + client.name in guest.opened) != (program == cms_binary):
                raise ValueError(f"Unexpected CMS client selection in {program.name}")
            if guest.empty_scans != (2 if program == cms_binary else 0):
                raise ValueError(f"CMS scan timing failed at step {status}: {guest.empty_scans}")
            if 218 <= status <= 233:
                raise ValueError(f"Pair service transport failed at step {status} in {program.name}")
            expected = [(65, 0), (65, 10_000_000), (65, 0), (66, 0), (66, 10_000_000)]
            expected += [(-1, 10_000_000)] * 4 + [(67, 0), (67, 10_000_000)]
            expected += [(86, 0), (87, 0), (88, 0)] + [(88, 10_000_000)] * 5 + [(88, 0)]
            if guest.inventory_waits != expected:
                raise ValueError(f"Startup inventory failed at {status}: {guest.inventory_waits}")
            if guest.wiring_cases != list(range(8)) or guest.port_opens != 6:
                raise ValueError(f"SPI selection failed at {status}: {guest.wiring_cases}, {guest.port_opens}")
            if guest.fd[85].pos != len(requests):
                raise ValueError(f"Missing foreground pairing requests, status {status}")
            if guest.fd[95].pos != len(calibration_inputs) or len(guest.calibrations) != 2:
                raise ValueError(f"Incomplete calibration responses, status {status}")
            if not guest.binder_initialized:
                raise ValueError(f"v74 Binder initialization failed, status {status}")
            if "/system/lib64/" + TRANSPORT not in guest.opened:
                raise ValueError(f"Missing v74 controller transport, status {status}")
            if any("/system" + path not in guest.opened for path in nordic_libs):
                raise ValueError(f"Factory Nordic dependencies not loaded, status {status}")
            if (guest.locked is not None or guest.transactions or guest.requests != 134 or
                    guest.loop_posts != [[0, 0], [3, 37], [0, 1], [0, 1], [0, 0], [0, 1]] or
                    guest.ring_updates != [1, 1, 0, 0, 1]):
                raise ValueError(f"Receiver discovery failed at step {status}, requests {guest.requests}, loop {guest.loop_posts}")
            if (guest.doorbells or not guest.interrupted or not guest.removing_at_stop or
                    guest.control_wakes != 9):
                raise ValueError(f"Pair owner failed: {status}, {guest.control_wakes}, {guest.doorbells}")
            if guest.wakes != len(fixtures) + 2 or guest.state_wakes != 15 or guest.imu_wakes != len(fixtures) + 2:
                raise ValueError(f"Wakes {guest.wakes}/{guest.state_wakes}/{guest.imu_wakes}, probe status {status}")
            if guest.fd[8].pos != len(configs):
                raise ValueError("Incomplete v74 stream setup")
            if status or guest.fd[5].pos != len(samples) or "/system/lib64/libfmq.so" not in guest.opened:
                raise ValueError(f"Queue probe failed at step {status}")
        except Exception:
            print(list(guest.trace), guest.stderr[-600:])
            raise
        return guest

    guest = replay(files, binary)
    cms_guest = replay(platform, cms_binary)
    if guest.pair_receipts != cms_guest.pair_receipts:
        raise ValueError("Vendor and system pairing candidates differ")
    from vrx_discovery import verify_lists

    catalog = verify_lists(sources, guest.catalog)
    imu_wire = bytes(guest.fd[1].data)
    if len(imu_wire) != 96 * len(fixtures):
        raise ValueError("Incomplete hand IMU readback")
    return {"records": len(fixtures), "interleaved_hands": True, "queue_depth": 2,
            "interrupted_wakes": 2, "wake_calls": guest.wakes,
            "receiver_loop": {"posts": guest.loop_posts, "accepted": [[2, 37], [0, 1], [0, 1], [0, 0], [0, 1]],
                              "unbound_yields_ticket": True, "state_only_right": True, "resume_queries": guest.resume_queries,
                              "stop_before_resume": True, "disconnect_left_only": True,
                              "pre_wake_skipped": 1, "future_deferred": 1, "bounded_drain": True,
                              "suspend_ends_session": True, "hardware_clock": False, "calibrated": False},
            "button_backpressure": {"idle_releases": 2, "superseded_press_removed": True,
                                    "disable_drops_pending": True, "pause_drops_pending": True},
            "streaming": {"dispatch": streaming_slots, "local_transactions": [3, 4],
                          "invalid_trigger_preserves_imu": True, "simulated_tokens": 2,
                          "activation_by_address": True, "state_before_enable": True,
                          "same_binding_resume": True, "rebind_requires_enable": True,
                          "stale_death_ignored": True, "death_during_attach": True,
                          "kernel_ipc": False, "radio_activation_verified": False},
            "provider": {"dispatch": provider_slots, "local_calls": True, "binder_registered": False,
                         "local_parcel": True, "kernel_ipc": False,
                         "catalog_sizes": [2, 1, 0], "null_client_rejected": ["state", "imu", "input"]},
            "prepare_dispatch": slots, "client_read_flag_preserved": True,
            "shared_client_queues": 3, "invalid_replacement_preserves_writer": True,
            "invalid_origin_cases": 12, "remote_death_verified": False,
            "imu": {"records": len(fixtures), "wire_bytes": 96, "full_retries": len(fixtures) - 2,
                    "interrupted_wakes": 2, "wake_calls": guest.imu_wakes, "synthetic_timing": True,
                    "calibrated": False, "physical_device": False},
            "session": {"factory_client_loaded": True,
                        "client_functions_resolved": ["get_memory", "start", "close", "set_vibration"],
                        "receiver_order": guest.ring_updates, "history_skipped_after_resume": True,
                        "full_rediscovery_after_pause": True,
                        "bound_masks": [17, 1, 16, 0], "single_hand_retirement": True,
                        "mismatched_start_rejected": True, "simulated_hal": True,
                        "library_sha256": hashlib.sha256(library.read_bytes()).hexdigest()},
            "management": {"dispatch": management_slots, "local_transactions": [2, 3, 4, 5, 6],
                           "receipt_consumed_once": True, "client_disposal_cancels": True,
                           "stock_wrapper_calls": ["construct", "scan", "pair", "unpair", "dispose"],
                           "unscoped_claim_rejected": True, "absent_owner_cancels_before_write": True,
                           "timeout_status": 1, "maintenance_rejected": True,
                           "remote_binder": False, "firmware_transfer": False},
            "pair_channel": {"client_sha256": hashlib.sha256(client_data).hexdigest(),
                             "client_dependencies": dependencies, "caller_domain": "cms_app", "caller_uid": 1000, "request_pid_bound": True,
                             "single_collection": True, "drop_before_io": True, "queue_time_counted": True,
                             "binder_handle_roundtrip": True, "peer_metadata_simulated": True,
                             "radio_states": ["unknown", "unbound", "offline", "online"],
                             "provisional_hidden": True, "radio_query_requires_cms": True,
                             "independent_link_state": True, "pose_inferred": False,
                             "service": "vendor.vrx.hardware.controller@1.0::IPairing/default",
                             "service_manager_simulated": True, "binder_transport_required": True,
                             "interface_hash": hash_bytes.hex(), "local_service_binder": True,
                             "control_wakes": guest.control_wakes, "interrupted_wait": guest.interrupted,
                             "cancel_during_preflight": True, "late_open_drained_by_same_owner": True,
                             "drained_removal": guest.removing_at_stop, "stop_before_write": True,
                             "active_wake_without_io": True, "busy_preserves_streams": True,
                             "v74_filter_dispatch": True, "scan_pending_empty": True, "wrapper_release_cancels_ticket": True,
                             "scan_denies_unpair": True, "scan_address_confirmed_once": True,
                             "registered": False, "kernel_ipc": False},
            "foreground_pairing": foreground,
            "pair_filter": inspect_pair_filter(sources, guest.pair_receipts),
            "pairing": {"first_pair_order": [1, 0], "confirmed_forget_order": [0, 1],
                        "wake_without_binding": True, "cancel_before_and_after_write": True,
                        "wrong_ack_blocked": True, "max_window_ns": 120_000_000_000,
                        "controller_firmware_changed": False, "hardware_io": False},
            "controller_service": {"binary": service.name, "dependencies": service_deps,
                                   "sha256": hashlib.sha256(service.read_bytes()).hexdigest(),
                                   "empty_host_reply_bytes": 20, "startup_inventory_reads": 5, "stop_before_discovery": True,
                                   "invalid_stop_rejected": True, "empty_inventory_accepted": True,
                                   "stop_during_scan_drained": True, "expired_query_rejected": True,
                                   "formal_start_before_inventory": True,
                                   "launched_on_device": False},
            "input_encoder": {"button_timestamp_bytes": [0, 8],
                              "timestamp_source": "converted_s1154_receiver_timestamp",
                              "imu_published": False, "imu_calibration_required": True,
                              "physical_timing_verified": False},
            "haptics": haptic_evidence(sources),
            "receiver_wiring": {"required": board, "rejected_before_command": len(guest.wiring_cases) - 1,
                                "live_device_verified": False},
            "identity_port": {"guest_requests": guest.requests, "stock_path": guest.port,
                              "stale_ack_rejected": True, "short_write_not_repeated": True,
                              "targeted_refresh": True, "hardware_io": False},
            "catalog": {**catalog, "unknown_start_rejected": True,
                        "stale_snapshot_rejected": True, "binder_registered": False},
            "state": {"records": 13, "right_first": True, "full_disconnect_retries": 2,
                      "idle_disconnect_flushed": True, "reconnect_after_disconnect": True,
                      "coalesced_battery_change": True,
                      "interrupted_wakes": 2, "wake_calls": guest.state_wakes},
            "full_retries": len(fixtures) - 2, "duplicate_rejections": len(fixtures),
            "runtime": PRO, "library": "VNDK30 libfmq", "physical_device": False}, imu_wire, guest.calibrations
