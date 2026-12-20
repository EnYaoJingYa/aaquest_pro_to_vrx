"""Adapt the VRX GPIO MR button and manual floor preview to Quest Pro v74.

Build from the unmodified APK in the locked Quest partition. Android loads
System.loadLibrary("guardian") from the app's ABI directory before the APK.
Do not edit the APK, its certificate, permissions, or AllowMRVRSwitching.
"""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import struct
from zipfile import ZIP_STORED, ZipFile

APP = "/priv-app/Guardian"
APK = APP + "/Guardian.apk"
DIR = APP + "/lib/arm64"
LIB = DIR + "/libguardian.so"
APK_PIN = "9cacbbc53e44566419661a4ef8b4b699f2fecedd70a836f665b53b2ef9a2cb65"
LIB_PIN = "ad15206eccec90b03e8d55c5d27e8427ceb4b4a59ef4bdfc7720fb91f2e28977"
PAGE = 4096
CHECK = 0x23FAEC
FLOOR = 0x19CD14
CHANGED = (FLOOR // PAGE, CHECK // PAGE)
PRIVATE_BLOCKS = len(CHANGED) + 2  # Tail and extent leaf
HEADER = 0x112000
PANTHER, SEACLIFF = 6, 3


def require(ok, reason):
    if not ok:
        raise ValueError("Guardian: " + reason)


def manual_floor(data: bytearray) -> None:
    """Seed the editable preview once per SetFloorHeightChildStateMachine."""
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
    # Six runs cannot fit in the four inode slots. Allocate one leaf through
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
            "shared_pages": len(data) // PAGE - len(CHANGED),
            "private_pages": len(CHANGED) + 1, "extent_pages": 1,
            "recipe_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
