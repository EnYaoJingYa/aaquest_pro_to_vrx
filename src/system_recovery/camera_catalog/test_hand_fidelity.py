"""Replay v74's camera selection against the VRX schedule without Android or ADB.

Only the fixed v74 build is supported. The guest runs request normalization,
candidate filtering and scoring, including the no-candidate case. The harness
supplies a single utility mode and models container lookups and libc calls.
It does not exercise the Android preference service or hand inference.
"""
import hashlib
import json
import struct
import unittest

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm64_const import (
    UC_ARM64_REG_SP as SP, UC_ARM64_REG_X29 as FP, UC_ARM64_REG_X30 as LR,
    UC_ARM64_REG_X0 as X0, UC_ARM64_REG_PC as PC,
)
from generate_camera_catalog import PROJECT, current_catalog


SERVICE = PROJECT / "inputs/quest_pro_v74/filesystem/system_ext/bin/trackingfidelityservice"
SERVICE_SHA = "aac9e16b6f7a85e79c2b963c3169994f673b62d42a7e8d26d0b4e230d6db2526"


def choose(binary, mode, requests):
    if hashlib.sha256(binary).hexdigest() != SERVICE_SHA:
        raise ValueError("Expected Quest Pro v74 trackingfidelityservice")
    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    vm.mem_map(0x1000, 0x100000)
    vm.mem_write(0x1000, binary[0x1000:])

    def put(address, *values):
        vm.mem_write(address, struct.pack("<" + "Q" * len(values), *values))

    def get(address):
        return struct.unpack("<Q", vm.mem_read(address, 8))[0]

    def string(address):
        return bytes(vm.mem_read(address, 64)).split(b"\0")[0]

    features = {string(get(i + 8)).decode(): get(i) for i in range(0x595c0, 0x596c0, 16)}
    levels = {f["name"]: f["levelRange"] for f in mode["fidelities"]}
    sp, owner, req, data, node, lookup = 0x80000, 0x90000, 0x91000, 0x92000, 0x93000, 0x94000
    vm.reg_write(SP, sp)
    vm.reg_write(FP, sp + 0xe0)
    vm.reg_write(X0 + 19, req)
    # The selector copies the vector of modes into a temporary linked list.
    # Populate both, so its final name-to-index lookup uses the original vector.
    put(sp + 0x40, owner)
    put(owner + 0x30, node + 16, node + 16 + 0xe8)
    put(sp + 0x58, node, node, 1)
    put(node, sp + 0x58, sp + 0x58)
    label = mode["name"].encode()
    if len(label) > 22:
        raise ValueError("Expected a short mode name")
    vm.mem_write(node + 16, bytes([len(label) * 2]) + label)
    put(req, data, data + 8 * len(requests))
    for index, (name, level) in enumerate(requests.items()):
        vm.mem_write(data + index * 8, struct.pack("<ii", features[name], level))

    def call(cpu, address, size, user):
        dest, src = cpu.reg_read(X0), cpu.reg_read(X0 + 1)
        if address in (0x2d4b8, 0x3d6a4):
            if dest == owner + 8:
                put(lookup + 0x28, 0)  # utility
                result = lookup
            elif dest == node + 0xd0:
                key = string(src + 1).decode()
                result = lookup if key in levels else 0
                if result:
                    cpu.mem_write(lookup + 0x28, struct.pack("<ii", *levels[key]))
            else:
                raise ValueError("Unknown v74 map")
        elif address == 0x55fd0:  # strlen
            result = len(string(dest))
        elif address == 0x55cf0:  # memcpy
            cpu.mem_write(dest, bytes(cpu.mem_read(src, cpu.reg_read(X0 + 2))))
            result = dest
        elif address == 0x55ff0:  # short string assignment
            cpu.mem_write(dest, bytes(cpu.mem_read(src, 24)))
            result = dest
        elif address in (0x33d80, 0x55d10, 0x55d00):  # destructor, delete, log
            result = 0
        else:
            raise ValueError(hex(address))
        cpu.reg_write(X0, result)
        cpu.reg_write(PC, cpu.reg_read(LR))

    for pc in (0x2d4b8, 0x3d6a4, 0x55fd0, 0x55cf0, 0x55ff0, 0x33d80, 0x55d10, 0x55d00):
        vm.hook_add(UC_HOOK_CODE, call, begin=pc, end=pc)
    vm.emu_start(0x4542c, 0x45c6c, count=5000)
    if vm.reg_read(PC) != 0x45c6c:
        raise ValueError("Selector did not reach its logging site")
    return vm.reg_read(X0 + 20), struct.unpack("<i", vm.mem_read(sp + 0x3c, 4))[0]


class HandFidelityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = SERVICE.read_bytes()
        cls.tracking = json.loads(current_catalog())["cameraSystems"]["worldTracking"]

    def test_idle_active_and_resume(self):
        mode = self.tracking["modes"][0]
        self.assertEqual(self.tracking["configurations"][mode["configuration"]]["frameRateVariant"],
                         "utility")
        # The two startup requests differ by iobt:0. Positive hand requests
        # below are synthetic and check each supported level, then release.
        for extra in ({}, {"iobt": 0}):
            for level in (0, 1, 2, 3, 4, 0):
                request = dict(hands=level, keyboard=0, scene_reconstruction=0, constellation=0, **extra)
                with self.subTest(request=request):
                    self.assertEqual(choose(self.service, mode, request), (0, 10 * len(request)))
        _, score = choose(self.service, mode, {"hands": 5})
        self.assertLess(score, 0)  # no handTrackingExtraSlots on this rig

    def test_positive_minimum_excludes_the_only_mode_when_idle(self):
        mode = self.tracking["modes"][0]
        active_only = dict(mode, fidelities=[dict(name="hands", levelRange=[1, 4]),
                                            dict(name="iot", levelRange=[2, 5])])
        request = dict(hands=0, keyboard=0, scene_reconstruction=0, constellation=0)
        self.assertEqual(choose(self.service, active_only, request), (1, -(1 << 31)))

    def test_controller_request_with_or_without_hand_tracking(self):
        base, combined = self.tracking["modes"]
        for hands in (0, 1, 4):
            for level in (0, 1, 2, 3, 4):
                request = dict(hands=hands, constellation=level, keyboard=0, iobt=0)
                if hands and level:
                    self.assertEqual(choose(self.service, base, request), (1, -(1 << 31)))
                    mode = combined
                else:
                    mode = base
                self.assertEqual(choose(self.service, mode, request), (0, 10 * len(request)))
