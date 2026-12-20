"""Rebuild VRX tracking, sensor, boot optics and power adaptations for SYSTEM_EXT."""

from __future__ import annotations

import argparse
import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE.parent / "mrengine"), str(ROOT / "toolchain/local/python-ext4")]
from build_mrengine import (
    Assembler, PROGRAM_HEADER, append_new_executable_page, branch, digest, file_digest, require,
    verify_tool,
)

STOCK = ROOT / "inputs/quest_pro_v74/partitions/quest_system_ext.img"
STOCK_SHA = "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b"
TARGETS = {
    "bin/mrsystemservice": "993f157c4df97b2fcb8263d7c58e4f83d815396b2fbb9c5ad932899f33226f90",
    "bin/trackingservice": "e5c764834f6b29110c1280a3719515297c552ce851d481327236a56a8ad3da24",
    "bin/vr_bootanimation": "ca24a8e74bc3f2258d365afb41cbdff0f7f057114116a584aa1363e418ec4e31",
    "etc/init/vr_bootanim.rc": "e72ba6cb3b84eb12b66cfcc9ecd36fe9871e8e6e9e5ec3e9b449941049ca81fa",
    "lib64/libvrxpowergate.so": "274be44101f1caadd0c09a3fce058c2211db275ff6770f977d0ef6213f7671a3",
    "lib64/libmemorybroker.so": "500292d548dfed3cdacdafd804162233e78ff0ae0833a063513c9091287ced7c",
    "lib64/libheadtracker.oculus.so": "43ab4c53b27d63ad3c6517778430b8b0142ed0b1593e6367df9812e26e240e0c",
    "lib64/libsensordatatransforms.so": "db9a168b6d3f9629db3d2578ac4c9992329bbfc60c9ff82c2286c14cf45c167a",
    "lib64/libtrackingengines.so": "373fa6c5991cd747e451eefd8dba2fa6a0f7f840326dba3b981c1d8b98654c4b",
    "lib64/libcmsservice-headset.so": "c8da7754e3514839e0cc81f26a50ef44e5fdcebc927bf5d09df21f96f541ab30",
}


def checked(data: bytes, expected: str, stage: str) -> bytes:
    """Bind a donor or intermediate result to its original receipt."""
    require(digest(data) == expected, f"{stage}: {digest(data)}")
    return data


def append_stub(data: bytes, asm: Assembler, source: str, symbol: str, entry: int, site: int,
                symbols: dict[str, int], link: bool = True) -> bytes:
    """Assemble into unused executable padding without moving the following segment."""
    slot = struct.unpack_from("<Q", data, 32)[0] + 2 * PROGRAM_HEADER.size
    rx = PROGRAM_HEADER.unpack_from(data, slot)
    following = PROGRAM_HEADER.unpack_from(data, slot + PROGRAM_HEADER.size)
    require(rx[:2] == (1, 5) and rx[2] == rx[3] and rx[5] == rx[6]
            and rx[2] + rx[5] == entry and following[0] == 1, "Unexpected executable layout")
    code, _ = asm.code(HERE / source, symbol, symbols, entry)
    stop = entry + len(code)
    require(code and stop <= min(following[2:4]) and not any(data[entry:stop]), "Stub overlaps occupied data")
    out = bytearray(data)
    out[entry:stop] = code
    struct.pack_into("<QQ", out, slot + 32, rx[5] + len(code), rx[6] + len(code))
    struct.pack_into("<I", out, site, branch(site, entry, link))
    return bytes(out)


def broker(data: bytes, asm: Assembler) -> bytes:
    """Replay the early successful-reader trace followed by V243's storage layout."""
    checked(data, "b9ccf7e566fb20105f06f65afe35b52cc5407d8e7ffe6b6b25ca2b15b6fd3f57", "broker")
    symbols = dict(broker_dup=0x2A610, broker_errno=0x2A640, broker_ipc_self=0x2A750,
                   broker_calling_pid=0x2A760, broker_calling_uid=0x2A980, broker_log=0x2A170)
    data = append_stub(data, asm, "vrx_broker_reader_trace.S", "vrx_broker_reader_trace", 0x2ABD0, 0x1B224, symbols)
    checked(data, "aacca80309214a24d7b9edb7cbfc208e532c5f62824dfe437918f9fe93810b84", "reader trace")
    return append_stub(data, asm, "vrx_broker_layout_v243.S", "vrx_layout", 0x2AC90, 0x2784C,
                       dict(vector_append=0x28E24, resume_layout=0x27888), link=False)


def consumer(data: bytes, asm: Assembler) -> bytes:
    """Preserve getLatestState and allocate one outcome bitset in BSS."""
    checked(data, "7d9a5d643aa28e1158495e16afbb48e89193775776620857d1b9d1dfeb920cff", "head")
    out = bytearray(append_stub(data, asm, "vrx_head_consumer_trace.S", "vrx_head_consumer_trace",
                              0x3570, 0x257C, dict(head_get_latest=0x2828, head_validate=0x34F0,
                                                  head_log=0x3480, head_trace_outcomes=0x54A0)))
    slot = 64 + 4 * PROGRAM_HEADER.size
    bss = PROGRAM_HEADER.unpack_from(data, slot)
    require(bss[:2] == (1, 6) and bss[3] == 0x5440 and bss[5:7] == (0, 0x60), "Head tracker BSS")
    struct.pack_into("<Q", out, slot + 40, 0x64)
    return bytes(out)


def transform(data: bytes, asm: Assembler) -> bytes:
    """Adapt camera layout (V255) and preserve controller host time (V316)."""
    checked(data, "6fa88a5c4024a0542a91c73e1eda56baa119832099c9e5bdb6259717d33e42cc", "transforms")
    data = append_stub(data, asm, "vrx_camera_layout_v255.S", "vrx_camera_layout",
                       0x27C70, 0x1462C, dict(copy_name=0x13A6C))
    checked(data, "d75725dacec842e60659168b83691350d8ff721297cd231bd4eb88318f03601c", "V255 transforms")
    require(data[0x25FC0:0x25FD0].hex() == "29010a8baaacd9d2aa39e8f22001629e", "Controller timestamp")
    return data[:0x25FC0] + bytes.fromhex("e9030aaa") + data[0x25FC4:]


def engines(data: bytes, asm: Assembler) -> bytes:
    """V259 restarts from v74 for the two camera engine call sites."""
    checked(data, "0ff65ba90a519d0e9869fd0711b912312ac1fd0f228cc00329f221c9d778f426", "engines")
    out, entry = append_new_executable_page(data, lambda pc: asm.code(
        HERE / "vrx_camera_engines_v259.S", "vrx_hand_setup", dict(construct_hand_config=0x275C950), pc)[0])
    for site, dest in ((0x20C5B2C, entry), (0x20BF8DC, entry + 8)):
        struct.pack_into("<I", out, site, branch(site, dest))
    return bytes(out)


SERVICE_SHA256 = "843cf8776fcfe88793ffc225006c9e47cfe368bcee8bcb38b89c177c60a7d34d"
VRX_SENSOR_LIST_SHA256 = "33e135c31323e559b9c83291489c07909da8f5f6bdaff74130594694d2b46381"
PATCH_SITES = (
    (0x70034, (0x910D23E8, 0x94037566)),
    (0x70064, (0xF941A7E0, 0xF9400008, 0xF9400109, 0x910F03E8, 0xD63F0120)),
    (0x701B8, (0x3915A3E8,)),
)


def adapt_trackingservice(source: bytes, instructions: bytes) -> bytes:
    """Apply the three fixed-size changes to the known donor executable."""
    if digest(source) != SERVICE_SHA256:
        raise ValueError("Unexpected Quest v74 trackingservice")
    if len(instructions) != sum(len(words) * 4 for _, words in PATCH_SITES):
        raise ValueError("Unexpected size of the ARM64 adaptation")
    result = bytearray(source)
    position = 0
    for address, words in PATCH_SITES:
        original = struct.pack(f"<{len(words)}I", *words)
        if source[address:address + len(original)] != original:
            raise ValueError(f"Original instructions differ at {address:#x}")
        result[address:address + len(original)] = instructions[position:position + len(original)]
        position += len(original)
    return bytes(result)


def outward(original: bytes) -> bytes:
    """V257 selects the outward sensors available on VRX."""
    require(digest(original) == "896659d2215f0f7a669f39042b582f9dbe8e8568df7249bafc753f018bac6312", "Unexpected v74 trackingservice")
    out = bytearray(original)

    def put(pc, opcode):
        struct.pack_into("<I", out, pc, opcode)

    def branch(pc, target):
        put(pc, 0x14000000 | (((target - pc) // 4) & 0x3ffffff))

    # The VRX has no inward cameras. Do not construct FaceTrackingApiGlue,
    # FaceTrackingGlue, their three binders or the engine vector entries.
    branch(0x74144, 0x748c8)  # InsideOutBodyTrackingGlue
    # TrackingFidelityModes takes a nullable FaceBreakdownListener. Its
    # native updateSettings path returns EX_UNSUPPORTED_OPERATION if absent.
    put(0x74ae4, 0xaa1f03ea)  # mov x10, xzr
    put(0x74afc, 0xf90257ff)  # str xzr, [sp, #0x4a8]

    # Preserve the final service owner and mark slots 6..8 as disengaged
    # for the original stack cleanup. No heap objects exist for these slots.
    put(0x7655c, struct.unpack_from("<I", original, 0x7659c)[0])
    put(0x76560, 0xd503201f)
    put(0x76588, 0x12800009)  # mov w9, #-1
    for i, offset in enumerate((0x680, 0x6a8, 0x6d0)):
        put(0x7658c + 4*i, 0xb90003e9 | ((offset // 4) << 10))
    branch(0x76598, 0x76620)

    # Compact the original 13-entry ServiceHost list to ten entries.
    # Source offsets [0,240), [360,520). The original copy ctor and
    # destruction loops still own all ten 40-byte C++ variants.
    put(0x766fc, 0x52800000 | (400 << 5))  # mov w0, #400
    put(0x7672c, 0xf100027f | (400 << 10))  # cmp x19, #400
    branch(0x76734, 0x765a0)
    put(0x765a0, 0xf100027f | (240 << 10))  # cmp x19, #240
    put(0x765a4, 0x8b130316)  # add x22, x24, x19
    put(0x765a8, 0x54000003 | (((0x76738 - 0x765a8) // 4) << 5))  # b.lo
    put(0x765ac, 0x910002d6 | (120 << 10))  # add x22, x22, #120
    branch(0x765b0, 0x76738)

    # No owner for the three omitted binders or FaceTrackingApiGlue.
    put(0x76a44, 0xd503201f)
    branch(0x76b6c, 0x76bfc)  # keep x19 = -1 for the next release
    branch(0x76c00, 0x76c24)
    return bytes(out)


def exposure(original: bytes) -> bytes:
    """V261 keeps the world tracking exposure configuration."""
    require(digest(original) == "6985f2fe0f41cf58bf2def5efc3788a8038eaeade16aba13e7b7b8116bd494de", "Expected V257 trackingservice")
    # v74 main passes vector<string>{"worldTracking","faceEye"} by value.
    # Keep the first copy and shrink allocation, size and capacity together.
    # Stack temporaries are still initialized and cleaned by the original code.
    out = bytearray(original)
    changes = {
        0x754c8: (0x52800600, 0x52800300),  # operator new(24)
        0x754dc: (0x910062c0, 0x14000003),  # jump over second copy to 0x754e8
        0x75528: (0x9100c2c8, 0x910062c8),  # end = capacity_end = begin + 24
    }
    for pc, (before, after) in changes.items():
        require(struct.unpack_from("<I", original, pc)[0] == before, hex(pc))
        struct.pack_into("<I", out, pc, after)
    return bytes(out)


def relative_branch(pc: int, target: int) -> int:
    """Encode forward or backward ARM64 B."""
    return 0x14000000 | (((target - pc) // 4) & 0x3ffffff)


def adapt_tracking(data: bytes) -> bytes:
    """V265 handles an absent self-track controller stream."""
    require(digest(data) == "62a1f3554b0877b78b64ae2a9557b0ebe94a337c208871e47bd85cc4202d1d4b", "Wrong trackingservice")
    out = bytearray(data)
    # V257 excludes FaceTrackingGlue. Use 16 bytes in its unreachable body.
    require(struct.unpack_from("<I", data, 0x74144)[0] == relative_branch(0x74144, 0x748c8), "Face glue live")
    original = struct.unpack_from("<I", data, 0xfa334)[0]
    require(original == 0xf94002a8, "SelftrackState thread field")
    struct.pack_into("<I", out, 0xfa334, relative_branch(0xfa334, 0x74148))
    # createZapStream at f96fc can yield null. The CtrlSelfTrack loop
    # unconditionally dereferences it at fb814. Exit via the mutex unlock
    # when absent, otherwise preserve v74's existing thread check.
    struct.pack_into("<4I", out, 0x74148,
                     0xf9404ea8,  # ldr x8,[x21,#0x98]
                     0xb4000008 | (((0xfa398 - 0x7414c) // 4) << 5),
                     original, relative_branch(0x74154, 0xfa338))
    return bytes(out)


def adapt_cms(data: bytes) -> bytes:
    """V265 adds the HMD-tracked Lenovo controller status entry."""
    require(digest(data) == "3c15d24c275a14ce5de98900646d71a1ab91a93bc35ccebd923a7a52e4e36d8e", "Wrong CMS")
    out = bytearray(data)
    # computeStatus. Keep the separate connection status validation at cd194.
    # The ten original keys are dense, so use direct indexing plus the same
    # key check at cd370. Only HMD-tracked VRX type 10 gets a new entry.
    require([struct.unpack_from("<I", data, 0x74518 + i * 8)[0]
             for i in range(10)] == list(range(10)), "Sparse table")
    struct.pack_into("<I", out, 0xcd324, 0x7100295f)  # cmp w10,#10
    # b.hi cd628 and adrp/add for original table remain in place.
    struct.pack_into("<10I", out, 0xcd334,
                     0x2a0a03e9,  # mov w9,w10
                     0x54000001 | (((0xcd370 - 0xcd338) // 4) << 5),  # b.ne
                     0xb941128b,  # ldr w11,[x20,#0x110]
                     0x3648000b | (((0xcd628 - 0xcd340) // 4) << 5),  # tbz w11,9
                     0x3750000b | (((0xcd628 - 0xcd344) // 4) << 5),  # tbnz w11,10
                     0x10000088,  # adr x8,cd358
                     0x2a1f03e9,  # mov w9,wzr
                     relative_branch(0xcd350, 0xcd370), 0xd503201f, 10)
    struct.pack_into("<I", out, 0xcd35c, 10)
    # cd370 compares key against w10. cd438 reads model ordinal from entry +4.
    return bytes(out)


ORIGINAL_BOOT = "accf3dcd2f259636cc8088eec9986f97dbf9445facdd709fd9d3b72a56fb3149"
NORMAL = b"const float ipd = 0.01f;"
VRX = b"const float ipd=-.0022f;"
SERVICE = b"""service charger /system/bin/charger
    class charger
    user system
    group system graphics input
    capabilities SYS_BOOT
    seclabel u:r:charger:s0"""


def boot(data: bytes) -> bytes:
    """Apply V275 boot-only projection and rotation."""
    require(digest(data) == ORIGINAL_BOOT, "v74 animation changed")
    require(data.count(NORMAL) == 1 and len(NORMAL) == len(VRX), "IPD")
    # The VRX 1154 stock logo's right eye is about 10px further right
    # in eye-local pixels. Shader offsets are in whole-display NDC.
    result = bytearray(data.replace(NORMAL, VRX))
    for site in (0x18d94, 0x197b4):
        require(data[site-4:site] == bytes.fromhex("e1031f2a"), "Rotation site")
        result[site:site+4] = bytes.fromhex("e0031f2a")  # mov w0,wzr
    return bytes(result)


def standby(data: bytes, library: bool = False) -> bytes:
    """Route only the two V285 consumers through the private standby transition."""
    old, new = b"libpowermonitor.so\0", b"libvrxpowergate.so\0"
    require(data.count(old) == 1 and new not in data, "Unexpected power dependency")
    data = data.replace(old, new)
    if library:
        require(data[0x7DC8:0x7DDC].hex() == "7f0b0071e10100545f070071a101005400028052", "Standby state")
        require(data[0x7C8C:0x7C98].hex() == "e00315aa2100805241000014", "Standby transition")
        data = data[:0x7DD8] + struct.pack("<I", relative_branch(0x7DD8, 0x7C8C)) + data[0x7DDC:]
        checked(data, "29177ff87706bc32d2b16087f42e62a48cbe3b26572a7a16ede7e5347a510007", "V285 standby")
        # V289: leave tracking asleep on an unmounted display-only wake.
        require(data[0x7A18:0x7A24].hex() == "198f48b8e00317aa8c200094", "State lock")
        out = bytearray(data)
        struct.pack_into("<I", out, 0x7A1C, relative_branch(0x7A1C, 0x7DDC))
        struct.pack_into("<8I", out, 0x7DDC, 0xAA1703E0, 0x350000D9, 0xB9400708, 0x35000088,
                         0x7100067F, 0x54000041, 0x2A1F03F3, relative_branch(0x7DF8, 0x7A20))
        return bytes(out)
    return data


def tracking(data: bytes, asm: Assembler) -> bytes:
    """Replay the V206, V257, V261, V265 and V285 service changes."""
    with tempfile.TemporaryDirectory(dir=asm.temporary_root) as tmp:
        subprocess.run([asm.clang, "--target=aarch64-linux-android32", "-c", HERE / "vrx_tracking_without_mag.S",
                        "-o", "mag.o"], check=True, cwd=tmp, timeout=120)
        subprocess.run([asm.objcopy, "-O", "binary", "--only-section=.text", "mag.o", "mag.bin"],
                       check=True, cwd=tmp, timeout=120)
        adapted = adapt_trackingservice(data, (Path(tmp) / "mag.bin").read_bytes())
    result = adapt_tracking(exposure(outward(adapted)))
    checked(result, "f1c5dec02b044be51dd5dee77ee469d8f29ec3b53da0795725d3ade654d29711", "V265")
    return standby(result)


def controllers(data: bytes, asm: Assembler) -> bytes:
    """Apply V273 late controller discovery over the V265 status table."""
    out = bytearray(adapt_cms(data))
    struct.pack_into("<I", out, 0xCD35C, 1)
    symbols = dict(lookup=0xA5740, assign_slot=0xA0234, initialize=0xA07CC, enable=0xCC6DC,
                   lock_slots=0x1522D0, unlock_slots=0x152330)
    return append_stub(bytes(out), asm, "vrx_cms_discovery_v273.S", "vrx_lookup", 0x153640, 0xA675C, symbols)


def build(asm: Assembler) -> dict[str, bytes]:
    """Read the original image only, requiring all adapted output identities."""
    from ext4 import Volume

    require(file_digest(STOCK) == STOCK_SHA, "Quest SYSTEM_EXT mismatch")
    persist = ROOT / "inputs/device/vrx_1154/vrx_persist.img"
    require(file_digest(persist) == "163d60cc37470d5d2a8969fd17f8e7a06a0fb9c74b48863a9e3f42d87ee49c5b",
            "VRX persist mismatch")
    with persist.open("rb") as stream:
        inventory = Volume(stream).inode_at("/sensors/sensors_list.txt").open().read()
        checked(inventory, VRX_SENSOR_LIST_SHA256, "VRX sensor inventory")
    with STOCK.open("rb") as stream:
        volume = Volume(stream)

        def read(name: str) -> bytes:
            return volume.inode_at("/" + name).open().read()

        override = SERVICE.replace(b"/system/bin/charger", b"/system_ext/bin/vrx-charger\n    override")
        files = {
            "bin/trackingservice": tracking(read("bin/trackingservice"), asm),
            "lib64/libmemorybroker.so": broker(read("lib64/libmemorybroker.so"), asm),
            "lib64/libheadtracker.oculus.so": consumer(read("lib64/libheadtracker.oculus.so"), asm),
            "lib64/libcmsservice-headset.so": controllers(read("lib64/libcmsservice-headset.so"), asm),
            "lib64/libsensordatatransforms.so": transform(read("lib64/libsensordatatransforms.so"), asm),
            "lib64/libtrackingengines.so": engines(read("lib64/libtrackingengines.so"), asm),
            "bin/mrsystemservice": standby(read("bin/mrsystemservice")),
            "lib64/libvrxpowergate.so": standby(read("lib64/libpowermonitor.so"), library=True),
            "bin/vr_bootanimation": boot(read("bin/vr_bootanimation")),
            "etc/init/vr_bootanim.rc": read("etc/init/vr_bootanim.rc").rstrip() + b"\n\n" + override + b"\n",
        }
    require(files.keys() == TARGETS.keys(), "Incomplete tracking output")
    for name, buf in files.items():
        checked(buf, TARGETS[name], name)
    return files


def main() -> int:
    """Run the pinned toolchain in a private build directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    dest = args.output_dir.resolve()
    require(dest.is_relative_to(ROOT / "out") and not dest.exists(), "Expected fresh output under out/")
    llvm = args.sdk_root.resolve() / "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
    pins = json.loads((HERE.parent / "mrengine/source-lock.json").read_text("utf-8"))["tool_pins"]
    tools = {name: verify_tool(llvm / name, pin) for name, pin in pins.items()}
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "out") as work:
        os.environ.update(TEMP=work, TMP=work)
        files = build(Assembler(tools, Path(work)))
    dest.mkdir()
    for name, buf in files.items():
        (dest / name).parent.mkdir(parents=True, exist_ok=True)
        (dest / name).write_bytes(buf)
    receipt = {
        "scope": "SYSTEM_EXT tracking and boot optics members only",
        "stock_sha256": STOCK_SHA,
        "tools": pins,
        "sources": {p.name: file_digest(p) for p in sorted(HERE.iterdir()) if p.suffix in (".S", ".py")},
        "members": {p: {"bytes": len(buf), "sha256": digest(buf)} for p, buf in files.items()},
    }
    (dest / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(files)} adapted members: {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
