"""Adapt the VRX GPIO MR button and manual floor preview to Quest Pro v74.

Build from the unmodified APK in the locked Quest partition. Android loads
System.loadLibrary("guardian") from the app's ABI directory before the APK.
Do not edit the APK, its certificate, permissions, or AllowMRVRSwitching.
"""

from hashlib import sha256
from io import BytesIO
import functools
import json
import subprocess
from pathlib import Path
import struct
from zipfile import ZIP_STORED, ZipFile

from vrx_controller_geometry import SCTRL_CONFIG, SCTRL_PIN, body_markers, controller_frames

APP = "/priv-app/Guardian"
APK = APP + "/Guardian.apk"
DIR = APP + "/lib/arm64"
LIB = DIR + "/libguardian.so"
APK_PIN = "9cacbbc53e44566419661a4ef8b4b699f2fecedd70a836f665b53b2ef9a2cb65"
LIB_PIN = "ad15206eccec90b03e8d55c5d27e8427ceb4b4a59ef4bdfc7720fb91f2e28977"
PAGE = 4096
CHECK = 0x23FAEC
FLOOR = 0x19CD14
CONTACT = 0x4E6DEC
RAW = 0x4E68B4
RING = 0x19CA2C
CONTACT_ASM = Path(__file__).with_name("guardian_contact.S")
CHANGED = (FLOOR // PAGE, 0x1DE, 0x1E1, CHECK // PAGE, CONTACT // PAGE)
PRIVATE_BLOCKS = len(CHANGED) + 2  # Tail and extent leaf
HEADER = 0x112000
PANTHER, SEACLIFF = 6, 3


def require(ok, reason):
    if not ok:
        raise ValueError("Guardian: " + reason)


def ring_vertices(raw: bytes) -> tuple[tuple[tuple[float, ...], ...], ...]:
    """Return physical outer LED positions in Quest slot order, left then right."""
    rings = []
    for hand, markers in enumerate(body_markers(raw)):
        # Left starts on the inner row, right starts on the outer row.
        leds = [p for p, _ in markers]
        outer, inner = leds[1-hand::2], leds[hand::2]
        require(min(y-z for _, y, z in outer) > max(y-z for _, y, z in inner),
                "unexpected SCTRL outer ring")
        rings.append(tuple(outer))
    return tuple(rings)


@functools.lru_cache(maxsize=1)
def contact_code(source: bytes) -> bytes:
    """Assemble the two fixed v74 regions in memory with the project NDK."""
    root = Path(__file__).resolve().parents[3]
    clang = root / "toolchain/local/android-sdk/ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin/clang.exe"
    pins = json.loads((Path(__file__).parent.parent / "mrengine/source-lock.json").read_bytes())
    require(sha256(clang.read_bytes()).hexdigest() == pins["tool_pins"]["clang.exe"],
            "unexpected AArch64 assembler")
    obj = subprocess.run([str(clang), "-cc1as", "-triple", "aarch64-linux-android",
                          "-filetype", "obj", "-o", "-", "-"], input=source,
                         stdout=subprocess.PIPE, check=True).stdout
    require(obj[:6] == b"\x7fELF\x02\x01" and obj[18:20] == b"\xb7\0", "expected ARM64 ELF")
    table, = struct.unpack_from("<Q", obj, 40)
    stride, count, strings = struct.unpack_from("<3H", obj, 58)
    sections = [struct.unpack_from("<II4Q", obj, table + i * stride) for i in range(count)]
    names = sections[strings][4]
    require(not any(s[1] in (4, 9) and s[5] for s in sections), "unresolved contact relocation")
    text, = [obj[s[4]:s[4]+s[5]] for s in sections if obj[names+s[0]:].startswith(b".text\0")]
    require(len(text) == 244 and text[-56:] == bytes(56), "contact code exceeds private regions")
    return text


def ring_contact(data: bytearray) -> None:
    """InputSourceView reads grd_aim_pose. Express the LED points in that frame."""
    require(struct.unpack_from("<Q", data, 0x5cdd08 + 0x38)[0] == 0x4e6684
            and struct.unpack_from("<Q", data, 0x5cdd08 + 0x58)[0] == 0x4e6d88
            and data[0x4e68b4:0x4e68c4].hex() == "e10f803de02300fde24b00bd08fddf08"
            and data[0x4e6de8:0x4e6df4].hex() == "20013fd6e8734039081b0034"
            and data[0x19ca04:0x19ca08] == struct.pack("<I", 0x14000010),
            "unexpected controller pose or floor dispatch")
    code = contact_code(CONTACT_ASM.read_bytes())
    rings = ring_vertices(SCTRL_CONFIG.read_bytes())
    aim = controller_frames()["aim"][4:]
    vertices = b"".join(struct.pack("<3bx", *(round((x - a) * 1024) for x, a in zip(p, aim)))
                        for ring in rings for p in ring)
    require(len(vertices) == 56, "expected two rows of seven contact points")
    data[RING:RING+24] = code[:24]
    data[CONTACT:CONTACT+220] = code[24:-56] + vertices
    struct.pack_into("<I", data, RAW, 0x14000000 | ((CONTACT+12-RAW) // 4))


def stationary_floor(data: bytearray) -> None:
    """Route only the initial stationaryStart transition through the manual floor state."""
    require(data[0x173e2:0x173f2] == b"stationaryStart\0"
            and data[0x1de9c8:0x1de9d0].hex() == "e84f40f9e1220091"
            and data[0x1de9f0:0x1de9f8].hex() == "c1f1ffb021880f91"
            and struct.unpack_from("<I", data, 0x1e0d34)[0] == 0x37280db4
            and data[0x1e1504:0x1e1514].hex() == "a1f1ffd021880f91e00314aad0ffff17",
            "unexpected stationary request or confirmation path")
    # v74 constructs the floor shared_ptr at SP+0x98 with control block x23.
    # Change both halves, including the temporary's retain and release.
    # The original floor -> stationaryComplete edge at 0x1de9c8 stays intact.
    for pc, old, new in STATIONARY_EDITS:
        require(struct.unpack_from("<I", data, pc)[0] == old, "unexpected stationary state")
        struct.pack_into("<I", data, pc, new)


STATIONARY_EDITS = (
    (0x1de4fc, 0xf94047e8, 0xf9404fe8), (0x1de500, 0x91002381, 0x910022e1),
    (0x1de508, 0xf90167fc, 0xf90167f7), (0x1de52c, 0x91002381, 0x910022e1),
    (0x1de53c, 0xf9400388, 0xf94002e8), (0x1de540, 0xaa1c03e0, 0xaa1703e0),
    (0x1de54c, 0xaa1c03e0, 0xaa1703e0),
    # Load the parent in callee-saved x20 before querying setup flags. Keep
    # the existing floor-only, cancel and forced-stationary decisions.
    (0x1e134c, 0xf9400668, 0xf9400674), (0x1e1350, 0xf940b100, 0xf940b280),
    (0x1e1368, 0xf9400674, 0x37d00960),  # tbnz w0,#26,0x1e1494
    (0x1e136c, 0x37d00940, 0x37280cc0),  # tbnz w0,#5,0x1e1504
)


def manual_floor(data: bytearray) -> None:
    """Use a fresh tracked height for each explicit floor setup or reset."""
    # Auto detection still supplies a preview. On VRX an invalid SLAM floor
    # can yield the stage origin. Do not register that as a completed floor.
    # Keep the native reset, cancel and chooseManualBoundary handlers, HMD
    # ceiling, and the setFloorHeight handler after a measured sample.
    def instruction(at, expected, new):
        require(struct.unpack_from("<I", data, at)[0] == expected, "unexpected floor handler")
        struct.pack_into("<I", data, at, new)

    def branch(at, target):
        return 0x14000000 | (((target - at) // 4) & 0x3ffffff)

    require(data[0x19fee:0x19ffd] == b"setFloorHeight\0" and
            data[0x19fb3:0x19fc4] == b"resetFloorHeight\0" and
            data[0x129f5:0x12a0a] == b"chooseManualBoundary\0", "unexpected floor events")
    # Use the vacated automatic-recording block on this same private page.
    # Both preview paths rejoin at the original native epilogue.
    instruction(0x19ca04, 0xf9409ec0, branch(0x19ca04, 0x19ca44))
    instruction(0x19c1d4, 0x34000b20, 0x34000000 | ((0x19ca08 - 0x19c1d4) // 4 << 5))
    struct.pack_into("<3I", data, 0x19ca08,
                     0x3946a288,  # ldrb w8,[x20,#0x1a8]
                     0x34000008 | (((0x19c888 - 0x19ca0c) // 4 & 0x7ffff) << 5),
                     branch(0x19ca10, 0x19c338))
    # Only the explicit manual-confirmation path at 19c67c has s8 set to
    # the approved preview. The v74 preference path can be disabled on
    # seacliff, and originally re-reads the active map after commit.
    # Pass this exact sample to GuardianMapDataMgr +0x1d0 -> MapMgr
    # +0x48 (SetUserPreferredGroundPlaneHeight). Guardian still owns
    # cancellation, map changes, spatial validation, and preference lifetime.
    handoff = 0x19c6e8
    expected = bytes.fromhex("8001003693a240f9680240f9e00313aa080941f900013fd6"
                             "680240f90900261ee00313aa08e940f9210160b200013fd6")
    require(data[handoff:handoff + len(expected)] == expected and
            struct.unpack_from("<I", data, 0x19c690)[0] == 0x1e204008 and
            struct.unpack_from("<Q", data, 0x5b5ba0 + 0x1d0)[0] == 0x28a518 and
            struct.unpack_from("<Q", data, 0x5b6650 + 0x48)[0] == 0x2931f0,
            "unexpected manual floor handoff")
    struct.pack_into("<6I", data, handoff,
                     0x3946a288,  # ldrb w8,[x20,#0x1a8]
                     0x34000168,  # cbz w8,19c718
                     0x1e283901,  # fsub s1,s8,s8
                     0x1e202028,  # fcmp s1,#0
                     0x54000106,  # b.vs 19c718
                     0xf940a293)  # ldr x19,[x20,#0x140]
    instruction(0x19c704, 0x1e260009, 0x1e260109)  # fmov w9,s8
    # Re-arm on resetFloorHeight and state re-entry, including pooled instances.
    for site, stub, load, parent in ((0x19c548, 0x19ca14, 0xf9400668, 8),
                                     (0x19c940, 0x19ca20, 0xf9400676, 22)):
        instruction(site, load, branch(site, stub))
        struct.pack_into("<3I", data, stub, load, 0x3900001f | (0x1a8 << 10) | (parent << 5),
                         branch(stub + 8, site + 4))
    # Both donors clear +0x1a8 in the constructor and set it on a manual
    # update. The old minimum could keep an inherited floor below reach.
    require(struct.unpack_from("<I", data, 0x19B7E4)[0] == 0x3906A27F
            and struct.unpack_from("<I", data, 0x19CDC4)[0] == 0x3906A288
            and struct.unpack_from("<I", data, 0x19CD00)[0] == 0x54000640,
            "unexpected floor lifecycle or optional height check")
    old = bytes.fromhex("88a240f9090140f9e00308aa290941f920013fd680a240f9"
                        "0840201e080040f9080941f900013fd60020291ecd000054")
    require(data[FLOOR:FLOOR + len(old)] == old, "unexpected floor preview")
    # Read the preview once instead of twice. Preserve the optional sample
    # check, HMD ceiling, adjustment, reset, cancel and explicit confirmation.
    struct.pack_into("<12I", data, FLOOR,
                     0x1E293921,  # fsub s1,s9,s9
                     0x1E202028,  # fcmp s1,#0
                     0x54000566,  # b.vs 19cdc8 (non-finite)
                     0x3946A288,  # ldrb w8,[x20,#0x1a8]
                     0x34000108,  # cbz w8,19cd44 (use first sample)
                     0xF940A280,  # ldr x0,[x20,#0x140]
                     0xF9400008,  # ldr x8,[x0]
                     0xF9410908,  # ldr x8,[x8,#0x210]
                     0xD63F0100,  # blr x8
                     0x1E204008,  # fmov s8,s0
                     0x1E292000,  # fcmp s0,s9
                     0x540000CD)  # b.le 19cd58 (stock fine adjustment)


def build(apk: bytes) -> bytes:
    require(sha256(apk).hexdigest() == APK_PIN, "unexpected Quest Pro APK")
    with ZipFile(BytesIO(apk)) as archive:
        entry = archive.getinfo("lib/arm64-v8a/libguardian.so")
        require(entry.compress_type == ZIP_STORED, "native library is compressed")
        original = archive.read(entry)
    require(sha256(original).hexdigest() == LIB_PIN, "unexpected Guardian version")
    require(apk[HEADER:HEADER + len(original)] == original, "unaligned APK library")
    # SetCurrentHMDType maps seacliff to 3 and panther to 6. This build
    # exclusively targets seacliff + VRX GPIO. Keep the rejection branch,
    # the vtable call to AllowMRVRSwitching and its result check intact.
    def cmp_w0(hmd):
        return 0x7100001F | (hmd << 10)

    require(struct.unpack_from("<II", original, CHECK) == (cmp_w0(PANTHER), 0x540003A1),
            "unexpected model check")
    adapted = bytearray(original)
    struct.pack_into("<I", adapted, CHECK, cmp_w0(SEACLIFF))
    manual_floor(adapted)
    stationary_floor(adapted)
    ring_contact(adapted)
    return bytes(adapted)


def private_data(data):
    pages = b"".join(data[i*PAGE:(i+1)*PAGE] for i in CHANGED)
    # Non-sparse block reserved for the extent leaf, then the exact tail.
    return pages + b"\xff" * PAGE + data[len(data)//PAGE*PAGE:]


def stage(work: Path, volume) -> list[str]:
    data = build(volume.inode_at(APK).open().read())
    (work / "guardian.pages").write_bytes(private_data(data))
    (work / "guardian.label").write_bytes(b"u:object_r:system_file:s0\0")
    commands = ["cd /"]
    for path in (APP + "/lib", DIR, LIB):
        if path == LIB:
            commands.extend(["cd " + DIR, "write guardian.pages libguardian.so", "cd /"])
        else:
            commands.append("mkdir " + path)
        commands.extend([f"set_inode_field {path} uid 0", f"set_inode_field {path} gid 0",
                         f"set_inode_field {path} mode " + ("0100644" if path == LIB else "040755"),
                         f"ea_set -f guardian.label {path} security.selinux"])
    return commands


def link_pages(stream, volume):
    """Share complete original pages on a read-only shared_blocks filesystem."""
    sb = volume.superblock
    require(volume.block_size == PAGE and sb.s_feature_ro_compat.value & 0x4000
            and not sb.s_feature_ro_compat.value & 0x400, "unsupported ext4 features")
    apk, lib = volume.inode_at(APK), volume.inode_at(LIB)
    data = build(apk.open().read())
    last = len(data) // PAGE
    require(lib.open().read() == private_data(data), "staged pages differ")
    original = list(apk.extents)
    require(len(original) == 1 and original[0].ee_block == 0 and original[0].is_initialized
            and original[0].len >= HEADER // PAGE + last + 1, "unexpected APK extents")
    first = original[0].ee_start + HEADER // PAGE
    private = [e.ee_start + i for e in lib.extents if e.is_initialized for i in range(e.len)]
    require(len(set(private)) == len(private) == PRIVATE_BLOCKS
            and lib.i_blocks_lo == PRIVATE_BLOCKS * (PAGE // 512)
            and all(0 < x < 2**32 and not original[0].ee_start <= x <
                    original[0].ee_start + original[0].len for x in private), "invalid private pages")
    extent_count = len(list(lib.extents))
    stream.seek(lib.offset + 40)
    require(struct.unpack("<HHHH", stream.read(8)) == (0xf30a, extent_count, 4, 0),
            "expected inline extents")
    # The runs cannot fit in the four inode slots. Allocate one leaf through
    # debugfs. This filesystem has no metadata checksums (checked above).
    runs, start = [], 0
    for index, physical in zip((*CHANGED, last), (*private[:-2], private[-1])):
        require(start < index, "unexpected patch page order")
        runs.extend([(start, index - start, first + start), (index, 1, physical)])
        start = index + 1
    leaf = bytearray(PAGE)
    struct.pack_into("<HHHHI", leaf, 0, 0xf30a, len(runs), (PAGE - 12)//12, 0, 0)
    for i, (logical, count, physical) in enumerate(runs, 1):
        struct.pack_into("<IHHI", leaf, 12*i, logical, count, 0, physical)
    stream.seek(private[-2] * PAGE)
    stream.write(leaf)
    stream.seek(lib.offset + 4)
    stream.write(struct.pack("<I", len(data)))
    stream.seek(lib.offset + 28)
    stream.write(struct.pack("<I", (last + 2) * (PAGE // 512)))
    stream.seek(lib.offset + 40)
    stream.write(struct.pack("<HHHHIIIHH", 0xf30a, 1, 4, 1, 0, 0, private[-2], 0, 0).ljust(60, b"\0"))
    stream.flush()


def verify(volume):
    data = build(volume.inode_at(APK).open().read())
    require(volume.inode_at(LIB).open().read() == data, "installed library differs")
    return {"apk_sha256": APK_PIN, "library_sha256": sha256(data).hexdigest(),
            "sctrl_geometry_sha256": SCTRL_PIN, "contact_points_per_hand": 7,
            "contact_source": sha256(CONTACT_ASM.read_bytes()).hexdigest(),
            "stationary_floor_confirmation": True,
            "shared_pages": len(data) // PAGE - len(CHANGED),
            "private_pages": len(CHANGED) + 1, "extent_pages": 1,
            "recipe_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
