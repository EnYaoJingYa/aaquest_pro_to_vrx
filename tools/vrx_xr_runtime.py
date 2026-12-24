"""Adapt the locked Quest Pro XR runtime shader for the VRX Adreno driver."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from ext4 import Directory, File, SymbolicLink, Volume
from partition_formats import protobuf
from vrx_ext4 import attrs, symlink_attrs, tool, tree
from vrx_sources import PRO, ROOT


APEX_PATH = "/apex/com.meta.xr.apex"
APEX_SHA = "ea82574d4cfc4cf1c50c941f6ea5ec06a59c115e32f23c24e7fc5595fa667056"
APEX_VERSION = 707792455
APK_PATH = "/priv-app/VrDriver/VrDriver.apk"
APK_SHA = "5fc08139831576c217378386404795987c37ed7a3d7066726d0585b282f01bd1"
APK_LIBRARY = "lib/arm64-v8a/libvrruntimeservice.so"
ROM_LIBRARY = "/priv-app/VrDriver/lib/arm64/libvrruntimeservice.so"
LIBRARY_SHA = "a1f723999c880b1a97f568e4a3687c1b1cfc7cd997506bb8a6f81fd2a8fec882"
PATCHED_LIBRARY_SHA = "3f449ade51101f8a181f1fbe22e2324bcd8e7542e074c270e87ff33369471398"

SHADER_OFFSET = 0x17AA18
SHADER_SIZE = 68417
SHADER_ORIGINAL_SHA = "0dbdfb416473d4256519055f766112a1745d40d841fe9b9e57f8a0e41a0314d5"
SHADER_ADAPTED_SHA = "a599a8814f19fd3868aeaec67ecff18f59338466527a9d31b966fb1f7d60557e"
LAYER_ANCHOR = "#define Layer LayersFS[layerIndex]\n"
HELPER = r"""
highp vec2 vrxGatherCoord(highp vec2 uv, highp vec2 offset) {
    highp vec4 dims = Layer.TextureDims;
    return (floor(uv * dims.xy - 0.5) + 0.5 + offset) * dims.zw;
}
#define VRX_GATHER_TAP(readTex, tex, uv, ch, x, y) readTex(tex, vrxGatherCoord((uv).xy, vec2(x, y)))[ch]
#define VRX_GATHER(readTex, tex, uv, ch) vec4(VRX_GATHER_TAP(readTex, tex, uv, ch, 0., 1.), VRX_GATHER_TAP(readTex, tex, uv, ch, 1., 1.), VRX_GATHER_TAP(readTex, tex, uv, ch, 1., 0.), VRX_GATHER_TAP(readTex, tex, uv, ch, 0., 0.))
"""

PAYLOAD_FS_BYTES = 64 * 1024**2
PAYLOAD_SIGNED_BYTES = 65 * 1024**2
FIXED_TIME = 1704067200
FIXED_DATE = "20240101000000"
AVB_TOOL = ROOT / "toolchain/local/avbtool_android_12l.py"
AVB_SHA = "a9ec360fc5395db9b72d36c03af59ff984f4eefcc349dc32a556de7f8ed892ab"
KEYS = ROOT / "inputs/device/rom_runtime_dev_keys"
KEY_SHA = {
    "avb.pem": "292ce2fdc8cbeefb1f3b138c7c754ae73192086acf8d7c6dec1222afdf17be15",
    "container.pk8": "c0b22de4765f793c93fce18c5475fef891b2ff64bb3917a766d1dcb53e41ede0",
    "container.x509.pem": "221ee7de12fd99a6fe531d8e5c75e8190a82be7946fd779650e98a26393e0e68",
}
SDK = ROOT / "toolchain/local/android-sdk"
BUILD_TOOLS = SDK / "build-tools/35.0.0"
JAVA = SDK / "jdk17tmp/jdk-17.0.20.1+1/bin/java.exe"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _replace_once(shader: str, old: str, new: str) -> str:
    if shader.count(old) != 1:
        raise ValueError(f"Unexpected shader source around {old!r}")
    return shader.replace(old, new)


def adapt_shader(binary: bytes) -> tuple[bytes, dict]:
    """Keep subsampled allocation and replace unsupported sampler functions."""
    _require(_sha(binary) == LIBRARY_SHA, "Unexpected locked libvrruntimeservice")
    stop = SHADER_OFFSET + SHADER_SIZE
    _require(binary[SHADER_OFFSET - 1] == 0 and binary[stop] == 0,
             "Expected the original NUL-terminated v74 shader template")
    original = binary[SHADER_OFFSET:stop]
    _require(_sha(original) == SHADER_ORIGINAL_SHA, "Unexpected locked v74 shader")
    shader = original.decode("ascii")
    shader = _replace_once(shader, LAYER_ANCHOR, LAYER_ANCHOR + HELPER)
    for index in range(4):
        layer = f"LAYER{index}"
        size_prefix = f"    #define {layer}_SIZE(tex, lod)"
        no_layer_size = f"{size_prefix} vec2(0.0)"
        texture_size = f"#else\n{size_prefix} textureSize( tex, lod )"
        existing_size = f"{no_layer_size}\n{texture_size}"
        size = (f"{no_layer_size}\n#elif defined({layer}_SUBSAMPLED)\n"
                f"{size_prefix} (Layer.TextureDims.xy)")
        shader = _replace_once(shader, existing_size, f"{size}\n{texture_size}")
        gather = f"    #define {layer}_GATHER(tex, coord, channel) vec4(0.0)\n"
        shader = _replace_once(
            shader,
            gather,
            gather + f"#elif defined({layer}_SUBSAMPLED)\n"
                     f"    #define {layer}_GATHER(tex, coord, channel) "
                     f"VRX_GATHER({layer}_TEXTURE, tex, coord, channel)\n",
        )

    # Keep both the address and explicit source length used by the native code.
    lines = shader.splitlines(keepends=True)
    excess = len(shader) - SHADER_SIZE
    continuation = False
    for index, line in enumerate(lines):
        if excess <= 0:
            break
        if not continuation:
            trim = min(excess, len(line) - len(line.lstrip(" \t")))
            lines[index] = line[trim:]
            excess -= trim
        continuation = line.rstrip("\r\n").endswith("\\")
    processed = "".join(lines).encode("ascii")
    _require(len(processed) <= SHADER_SIZE,
             "The compatible shader must fit the original .rodata entry")
    replacement = processed.ljust(SHADER_SIZE, b" ")
    _require(_sha(replacement) == SHADER_ADAPTED_SHA, "Adapted shader digest mismatch")
    adapted = binary[:SHADER_OFFSET] + replacement + binary[stop:]
    _require(_sha(adapted) == PATCHED_LIBRARY_SHA,
             "Adapted runtime library digest mismatch")
    return adapted, {
        "offset": f"0x{SHADER_OFFSET:x}",
        "bytes": SHADER_SIZE,
        "original_sha256": SHADER_ORIGINAL_SHA,
        "adapted_sha256": SHADER_ADAPTED_SHA,
        "scope": (
            "Keep subsampled render targets; replace textureSize and textureGather "
            "on those targets with the donor TextureDims and four explicit taps."
        ),
    }


def _inventory(volume: Volume) -> dict[str, tuple]:
    result = {}
    for path, node in tree(volume):
        if isinstance(node, Directory):
            result[path] = ("directory", attrs(node, directory=True))
        elif isinstance(node, SymbolicLink):
            result[path] = ("symlink", symlink_attrs(node), node.readlink())
        elif isinstance(node, File):
            with node.open() as stream:
                digest = hashlib.sha256(stream.read()).hexdigest()
            result[path] = ("file", attrs(node), digest)
        else:
            raise ValueError("Unsupported APEX payload inode: " + path)
    return result


def _metadata(batch: list[str], work: Path, path: str, metadata: tuple, counter: list[int]) -> None:
    uid, gid, mode, label = metadata
    batch.extend([
        f"set_inode_field {path} uid {uid}",
        f"set_inode_field {path} gid {gid}",
        f"set_inode_field {path} mode 0{mode:o}",
    ])
    name = f"xattr_{counter[0]}"
    counter[0] += 1
    (work / name).write_bytes(label)
    batch.append(f"ea_set -f {name} {path} security.selinux")


def _install_file(batch: list[str], work: Path, source: Path, destination: str,
                  metadata: tuple, counter: list[int]) -> None:
    parent, _, name = destination.rpartition("/")
    batch.extend([f"cd {parent or '/'}", f"write {source.name} {name}", "cd /"])
    _metadata(batch, work, destination, metadata, counter)


def _recreate_payload(original_payload: bytes, library: bytes,
                      work: Path) -> tuple[bytes, dict]:
    original = Volume(io.BufferedReader(io.BytesIO(original_payload)))
    baseline = _inventory(original)
    filesystem_size = original.superblock.s_blocks_count_lo * original.block_size
    _require(0 < filesystem_size <= len(original_payload),
             "Unexpected APEX payload geometry")
    uuid = str(original.uuid)
    image = work / "apex_payload.img"
    tool(work, "mke2fs", "-t", "ext4", "-b", "4096", "-I", "256",
         "-N", "256", "-m", "0", "-U", uuid,
         "-O", "^has_journal,^64bit,^metadata_csum",
         image.name, str(PAYLOAD_FS_BYTES // 4096))

    counter = [0]
    batch: list[str] = []
    directories = sorted(
        ((path, row) for path, row in baseline.items() if row[0] == "directory"),
        key=lambda item: (item[0].count("/"), item[0]),
    )
    for path, (_, metadata) in directories:
        if path not in ("/", "/lost+found"):
            batch.append("mkdir " + path)
        _metadata(batch, work, path, metadata, counter)

    file_index = 0
    for path, row in baseline.items():
        kind = row[0]
        if kind == "file":
            node = original.inode_at(path)
            with node.open() as stream:
                data = stream.read()
            source = work / f"stock_{file_index}"
            file_index += 1
            source.write_bytes(data)
            _install_file(batch, work, source, path, row[1], counter)
        elif kind == "symlink":
            target = row[2].decode("ascii")
            _require(not re.search(r"\s", target), "Unsupported whitespace in APEX symlink")
            batch.append(f"symlink {path} {target}")
            _metadata(batch, work, path, row[1], counter)

    directory_metadata = original.inode_at("/priv-app/VrDriver")
    directory_attrs = attrs(directory_metadata, directory=True)
    library_attrs = attrs(original.inode_at("/lib64/libc++_shared.so"))
    for path in ("/priv-app/VrDriver/lib", "/priv-app/VrDriver/lib/arm64"):
        batch.append("mkdir " + path)
        _metadata(batch, work, path, directory_attrs, counter)
    source = work / "libvrruntimeservice.so"
    source.write_bytes(library)
    _install_file(batch, work, source, ROM_LIBRARY, library_attrs, counter)
    for path in (*baseline, "/priv-app/VrDriver/lib",
                 "/priv-app/VrDriver/lib/arm64", ROM_LIBRARY):
        for field in ("atime", "ctime", "mtime", "crtime"):
            batch.append(f"set_inode_field {path} {field} {FIXED_DATE}")

    script = work / "payload.debugfs.txt"
    script.write_text("\n".join(batch) + "\n", encoding="ascii")
    tool(work, "debugfs", "-w", "-f", script.name, image.name)
    tool(work, "e2fsck", "-fn", image.name)

    raw = bytearray(image.read_bytes())
    # mke2fs writes wall-clock and random hash-seed fields that are irrelevant
    # to the mounted APEX. Pin them so clean builds produce one byte identity.
    for relative in (0x30, 0x40, 0x108):
        start = 1024 + relative
        raw[start:start + 4] = FIXED_TIME.to_bytes(4, "little")
    seed = hashlib.sha256(uuid.encode("ascii")).digest()[:16]
    raw[1024 + 0xEC:1024 + 0xFC] = seed
    block_size = 1024 << int.from_bytes(raw[1024 + 24:1024 + 28], "little")
    group_table = block_size
    inode_table = int.from_bytes(
        raw[group_table + 8:group_table + 12], "little"
    ) * block_size
    inode_size = int.from_bytes(raw[1024 + 0x58:1024 + 0x5A], "little")
    # Reserved inodes 1..10 are not reachable through debugfs path commands,
    # while mke2fs leaves wall-clock values in some of them.
    for number in range(1, 11):
        start = inode_table + (number - 1) * inode_size
        for relative in (8, 12, 16, 144):
            value = int.from_bytes(raw[start + relative:start + relative + 4], "little")
            if value not in (0, FIXED_TIME):
                raw[start + relative:start + relative + 4] = FIXED_TIME.to_bytes(4, "little")
    image.write_bytes(raw)

    with image.open("rb") as stream:
        rebuilt = Volume(stream)
        actual = _inventory(rebuilt)
    expected = dict(baseline)
    for path in ("/priv-app/VrDriver/lib", "/priv-app/VrDriver/lib/arm64"):
        expected[path] = ("directory", directory_attrs)
    expected[ROM_LIBRARY] = ("file", library_attrs, _sha(library))
    _require(actual == expected, "Recreated APEX payload inventory mismatch")
    data = image.read_bytes()
    _require(len(data) == PAYLOAD_FS_BYTES, "Unexpected rebuilt APEX payload size")
    return data, {
        "filesystem_bytes": PAYLOAD_FS_BYTES,
        "filesystem_sha256": _sha(data),
        "added_paths": ["/priv-app/VrDriver/lib", "/priv-app/VrDriver/lib/arm64", ROM_LIBRARY],
        "original_entries_preserved": True,
    }


def _run(executable: Path, work: Path, *args: str) -> bytes:
    completed = subprocess.run(
        [str(executable), *args],
        cwd=work,
        env=dict(os.environ, TMP=str(work), TEMP=str(work), LC_ALL="C", TZ="UTC"),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=300,
    )
    if completed.returncode:
        raise ValueError(
            f"{executable.name} exit {completed.returncode}: "
            + completed.stdout.decode("utf-8", "replace")[-1800:]
        )
    return completed.stdout


def _verify_toolchain() -> None:
    _require(_sha(AVB_TOOL.read_bytes()) == AVB_SHA, "Unexpected avbtool implementation")
    for name, expected in KEY_SHA.items():
        path = KEYS / name
        _require(path.is_file() and _sha(path.read_bytes()) == expected,
                 "Unexpected ROM runtime development key: " + name)
    for path in (BUILD_TOOLS / "zipalign.exe",
                 BUILD_TOOLS / "lib/apksigner.jar", JAVA):
        _require(path.is_file(), "Missing staged Android build tool: " + str(path))


def _sign_apex(original: bytes, payload: bytes, work: Path) -> bytes:
    _verify_toolchain()
    unsigned_payload = work / "apex_payload.img"
    unsigned_payload.write_bytes(payload)
    windows_temp = (
        "import functools, runpy, sys, tempfile; "
        "tempfile.NamedTemporaryFile = functools.partial("
        "tempfile.NamedTemporaryFile, delete=False); "
        "sys.argv = sys.argv[1:]; "
        "runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    avb = [sys.executable, "-I", "-B", "-c", windows_temp, str(AVB_TOOL)]

    def avbtool(*arguments: str) -> bytes:
        completed = subprocess.run(
            [*avb, *arguments],
            cwd=work,
            env=dict(os.environ, TMP=str(work), TEMP=str(work), LC_ALL="C", TZ="UTC"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=300,
        )
        if completed.returncode:
            raise ValueError(
                f"avbtool exit {completed.returncode}: "
                + completed.stdout.decode("utf-8", "replace")[-1800:]
            )
        return completed.stdout

    avbtool(
        "add_hashtree_footer",
        "--image", unsigned_payload.name,
        "--partition_size", str(PAYLOAD_SIGNED_BYTES),
        "--algorithm", "SHA256_RSA4096",
        "--key", str(KEYS / "avb.pem"),
        "--hash_algorithm", "sha256",
        "--salt", _sha(payload),
        "--do_not_generate_fec",
        "--prop", "apex.key:vrx-quest-v74-xr",
    )
    avbtool("verify_image", "--image", unsigned_payload.name,
            "--key", str(KEYS / "avb.pem"))
    avbtool("extract_public_key", "--key", str(KEYS / "avb.pem"),
            "--output", "apex_pubkey")

    unsigned_apex = work / "unsigned.apex"
    aligned_apex = work / "aligned.apex"
    signed_apex = work / "com.meta.xr.apex"
    with ZipFile(io.BytesIO(original)) as source, ZipFile(unsigned_apex, "w", ZIP_STORED) as target:
        for name in source.namelist():
            if name.startswith("META-INF/"):
                continue
            original_info = source.getinfo(name)
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_STORED
            info.external_attr = original_info.external_attr
            info.internal_attr = original_info.internal_attr
            info.create_system = original_info.create_system
            if name == "apex_payload.img":
                target.writestr(info, unsigned_payload.read_bytes())
            elif name == "apex_pubkey":
                target.writestr(info, (work / "apex_pubkey").read_bytes())
            else:
                target.writestr(info, source.read(name))
    _run(BUILD_TOOLS / "zipalign.exe", work, "-f", "4096",
         unsigned_apex.name, aligned_apex.name)
    signer = BUILD_TOOLS / "lib/apksigner.jar"
    _run(JAVA, work, "-jar", str(signer), "sign",
         "--min-sdk-version", "32", "--v1-signing-enabled", "false",
         "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
         "--v4-signing-enabled", "false", "--alignment-preserved", "true",
         "--key", str(KEYS / "container.pk8"),
         "--cert", str(KEYS / "container.x509.pem"),
         "--out", signed_apex.name, aligned_apex.name)
    _run(JAVA, work, "-jar", str(signer), "verify",
         "--min-sdk-version", "32", "--verbose", signed_apex.name)
    _run(BUILD_TOOLS / "zipalign.exe", work, "-c", "4096", signed_apex.name)
    signed = signed_apex.read_bytes()
    with ZipFile(io.BytesIO(signed)) as archive:
        _require(archive.getinfo("apex_payload.img").compress_type == ZIP_STORED,
                 "Signed APEX payload is compressed")
        _require(archive.read("apex_payload.img") == unsigned_payload.read_bytes(),
                 "Signed APEX payload mismatch")
        _require(archive.read("apex_pubkey") == (work / "apex_pubkey").read_bytes(),
                 "Signed APEX public key mismatch")
    return signed


def adapt_apex(original: bytes) -> tuple[bytes, dict]:
    """Patch the runtime shader, preserve the APK, and sign the external library APEX."""
    _require(_sha(original) == APEX_SHA, "Unexpected locked Quest Pro XR APEX")
    with ZipFile(io.BytesIO(original)) as archive:
        manifest = protobuf(archive.read("apex_manifest.pb"))
        _require(manifest.get(1) == [b"com.meta.xr"] and
                 manifest.get(2) == [APEX_VERSION],
                 "Unexpected Quest XR APEX identity or version")
        payload = archive.read("apex_payload.img")
    volume = Volume(io.BufferedReader(io.BytesIO(payload)))
    with volume.inode_at(APK_PATH).open() as stream:
        apk = stream.read()
    _require(_sha(apk) == APK_SHA, "Unexpected locked VrDriver APK")
    with ZipFile(io.BytesIO(apk)) as driver:
        library = driver.read(APK_LIBRARY)
    patched, shader = adapt_shader(library)

    with tempfile.TemporaryDirectory(prefix=".vrx-xr-", dir=ROOT / "out") as temporary:
        work = Path(temporary)
        rebuilt, payload_details = _recreate_payload(payload, patched, work)
        signed = _sign_apex(original, rebuilt, work)

    with ZipFile(io.BytesIO(signed)) as archive:
        signed_payload = archive.read("apex_payload.img")
    signed_volume = Volume(io.BufferedReader(io.BytesIO(signed_payload)))
    with signed_volume.inode_at(ROM_LIBRARY).open() as stream:
        installed = stream.read()
    _require(installed == patched, "Installed external runtime library mismatch")
    with signed_volume.inode_at(APK_PATH).open() as stream:
        _require(stream.read() == apk, "VrDriver APK signature source changed")
    return signed, {
        "source": "locked_quest_pro_v74_resigned_runtime_apex",
        "original_apex_sha256": APEX_SHA,
        "patched_apex_sha256": _sha(signed),
        "apex_version": APEX_VERSION,
        "original_apk_sha256": APK_SHA,
        "original_library_sha256": LIBRARY_SHA,
        "patched_library_sha256": PATCHED_LIBRARY_SHA,
        "external_library_path": ROM_LIBRARY,
        "shader": shader,
        "payload": payload_details,
        "signing": {
            "container_certificate_sha256": KEY_SHA["container.x509.pem"],
            "avb_key_sha256": KEY_SHA["avb.pem"],
            "v2_v3_signed": True,
            "zipalign": 4096,
            "apk_repacked": False,
        },
        "device_verified": False,
    }


def install_new(fs, sources) -> dict:
    """Install the adapted XR APEX at the new ODM path with donor metadata."""
    original = sources.read(PRO, "odm", APEX_PATH)
    patched, details = adapt_apex(original)
    donor = sources.volume(PRO, "odm")
    fs.write(APEX_PATH, patched, attrs(donor.inode_at(APEX_PATH)))
    return details


def verify_image(image: Path, details: dict) -> None:
    """Reject an APEX whose extents extend past the finished ODM filesystem."""
    with image.open("rb") as stream:
        volume = Volume(stream)
        inode = volume.inode_at(APEX_PATH)
        total = volume.superblock.s_blocks_count_lo
        _require(inode.has_extents, "XR APEX is not extent-backed")
        for extent in inode.extents:
            _require(extent.ee_start + extent.len <= total,
                     "XR APEX extent exceeds the ODM filesystem")
        with inode.open() as content:
            installed = content.read()
    _require(len(installed) == inode.i_size, "Truncated XR APEX in ODM")
    _require(_sha(installed) == details["patched_apex_sha256"],
             "Installed XR APEX digest mismatch")
    details["installed_verified"] = True


def inspect(fs, sources) -> dict:
    """Recompute the source adaptation and compare the assembled APEX exactly."""
    expected, details = adapt_apex(sources.read(PRO, "odm", APEX_PATH))
    _require(fs.read("", "odm", APEX_PATH) == expected,
             "Assembled XR APEX differs from the reviewed shader adaptation")
    return {**details, "installed_verified": True}
