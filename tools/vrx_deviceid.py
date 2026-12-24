"""Classify the S1154 board as the Seacliff family expected by v74 VrRuntime.

The VRX bootloader exposes ``ro.boot.hardware=qcom`` while the product device
is ``seacliff``. The locked Quest Pro v74 libdeviceid implementation keys its
device family only on ``ro.boot.hardware`` and falls back to ``Unknown`` for
that pair. VrRuntimeService maps the unknown family to device type 10, which
has no governor configuration and aborts during startup.

This module changes only the family returned by ``OVR::OS::GetDeviceType``.
The VRX model, board calibration, serial, peripheral identity and capability
declarations remain from the VRX inputs.
"""
from __future__ import annotations

import hashlib

LIB = "/lib64/libdeviceid.so"
DONOR_SHA256 = "e7243d37068a183c89406001090b5e450843a6248734e3422b735db0cd3b1455"
GET_DEVICE_TYPE = 0x53D4
PATCH_OFFSET = 0x5414
EXPECTED = bytes.fromhex("ea834039")
# b 0x56a8; the target constructs std::string("Seacliff").
BRANCH_TO_SEACLIFF = (0x140000A5).to_bytes(4, "little")


def install(fs) -> dict:
    data = fs.original(LIB)
    digest = hashlib.sha256(data).hexdigest()
    if digest != DONOR_SHA256:
        raise ValueError("Unexpected libdeviceid donor: " + digest)
    if data[PATCH_OFFSET:PATCH_OFFSET + 4] != EXPECTED:
        raise ValueError("Unexpected libdeviceid GetDeviceType entry")
    patched = bytearray(data)
    patched[PATCH_OFFSET:PATCH_OFFSET + 4] = BRANCH_TO_SEACLIFF
    fs.write(LIB, bytes(patched))
    return {
        "library": LIB,
        "donor_sha256": digest,
        "patched_sha256": hashlib.sha256(patched).hexdigest(),
        "family": "seacliff",
        "source": "locked_quest_pro_v74_binary_patch",
        "device_verified": False,
    }
