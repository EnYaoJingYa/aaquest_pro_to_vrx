"""Integrate the Quest v74 runtime adaptation into the VRX ROM's ODM image."""

import argparse
from hashlib import sha256 as hash_bytes
from io import BufferedReader, BytesIO
import json
import os
from pathlib import Path
from struct import pack, unpack_from
import subprocess
import sys
from zipfile import ZIP_STORED, ZipFile

from audit_boot import Volume, file_bytes
from build_boot_probe import install_commands, metadata, run
from build_xr_odm_probe import APEX, APEX_SHA256, _metadata_commands, _tree, recreate_filesystem
from stage_xr_inputs import HERE, sha256


PROJECT = Path(__file__).resolve().parents[3]
SDK = Path(os.environ.get("VRX_ANDROID_SDK", "E:/Gao_Ji/Ni_Xiang/android-sdk"))
BUILD_TOOLS = SDK / "build-tools" / "35.0.0"
JAVA = SDK / "jdk17tmp" / "jdk-17.0.20.1+1" / "bin" / "java.exe"
TOOLS = PROJECT / "toolchain" / "local" / "ext4"
AVB_TOOL = Path(__file__).resolve().parent / "avbtool_android_12l.py"
AVB_TOOL_SHA256 = "b86c78cdb3b8b873d7bae9f82047dcd926ea934f490bf66f08e1085b647de9c9"
V7 = HERE / "probe_usb_v7_vrdevice"
V8 = HERE / "probe_usb_v8_runtime"
V9 = HERE / "probe_usb_v9_performance"
MIB = 1024**2
PAYLOAD_FS_BYTES = 64 * MIB
PAYLOAD_SIGNED_BYTES = 65 * MIB
ODM_BYTES = 80 * MIB
APP = "/priv-app/VrDriver"
APK = f"{APP}/VrDriver.apk"
LIBRARY = "libvrruntimeservice.so"
ROM_LIBRARY = f"{APP}/lib/arm64/{LIBRARY}"
ORIGINAL_LIB_SHA256 = "a1f723999c880b1a97f568e4a3687c1b1cfc7cd997506bb8a6f81fd2a8fec882"
MISSING_PROFILE = 0x6C37E8
DISABLED = 0x6C38B8
PROFILE_SELECTOR_FATAL = 0x6A1498
BOOST_UNSUPPORTED = 0x6A0430
NO_EXTRA_BOOST = 0x6A0468


def adapt_runtime(binary: bytes, keep_current_profile: bool = False, stock_boost_policy: bool = False) -> bytes:
    """Use the original disabled return when the model has no utilization profile."""
    if hash_bytes(binary).hexdigest() != ORIGINAL_LIB_SHA256:
        raise ValueError("Expected the original Quest v74 arm64 runtime")
    # The RX PT_LOAD coincides with file offsets for this verified build. The
    # compare checks the end-of-map sentinel. Keep the manager and the normal
    # path for all devices with a profile. No clock or thermal limits are edited.
    if (unpack_from("<2I", binary, MISSING_PROFILE - 4) != (0xEB0802BF, 0x54000860)
            or unpack_from("<2I", binary, DISABLED) != (0x2A1F03E0, 0x3900027F)):
        raise ValueError("Unexpected profile lookup or disabled return")
    displacement = (DISABLED - MISSING_PROFILE) // 4
    adapted = bytearray(binary)
    adapted[MISSING_PROFILE:MISSING_PROFILE + 4] = pack("<I", 0x54000000 | (displacement << 5))
    if keep_current_profile:
        if (unpack_from("<2I", binary, 0x6A12F4) != (0xF9432008, 0xB4000D08)
                or unpack_from("<2I", binary, PROFILE_SELECTOR_FATAL) != (0xA9BF7BFD, 0x910003FD)
                or unpack_from("<4I", binary, 0x6A1948) != (0x97FFFE6B, 0x394A0288, 0x6B20011F, 0x540000C0)):
            raise ValueError("Unexpected profile-selector caller or missing-profile branch")
        # When there is no table, return the currently applied profile byte.
        # The caller compares it against the same field and skips applying a
        # new profile. Later performance reporting and VRX thermal control run.
        adapted[PROFILE_SELECTOR_FATAL:PROFILE_SELECTOR_FATAL + 8] = pack("<2I", 0x394A0000, 0xD65F03C0)
    if stock_boost_policy:
        if (unpack_from("<3I", binary, BOOST_UNSUPPORTED - 8) != (0xB94156C3, 0x71001C7F, 0x54001048)
                or unpack_from("<3I", binary, NO_EXTRA_BOOST) != (0xAA1803F5, 0xAA1B03F8, 0xB90037FF)):
            raise ValueError("Unexpected model-specific VR boost calculation")
        # W3 contains the Quest model. Unknown VRX models take the same path
        # as boards without the optional VR_MODE_BOOSTED request. This branch
        # leaves the thermal-data calculation and publication in place.
        displacement = (NO_EXTRA_BOOST - BOOST_UNSUPPORTED) // 4
        adapted[BOOST_UNSUPPORTED:BOOST_UNSUPPORTED + 4] = pack("<I", 0x54000008 | (displacement << 5))
    return bytes(adapted)


def grow_image(original: bytes, image: Path, size: int) -> None:
    """Copy the ext4 body and expand it, excluding any old AVB footer."""
    volume = Volume(BufferedReader(BytesIO(original)))
    filesystem_size = volume.superblock.s_blocks_count_lo * volume.block_size
    if not 0 < filesystem_size <= len(original) < size:
        raise ValueError(f"Unexpected ext4 geometry for {image.name}")
    image.write_bytes(original[:filesystem_size])
    fsck = TOOLS / "e2fsck.exe"
    result = subprocess.run([str(fsck), "-fy", "-E", "unshare_blocks", image.name], cwd=image.parent)
    if result.returncode not in (0, 1):
        result.check_returncode()
    with image.open("r+b") as stream:
        stream.truncate(size)
    run(TOOLS / "resize2fs.exe", image.parent, image.name)


def write_files(image: Path, batch: list[str]) -> None:
    script = image.with_suffix(".debugfs.txt")
    script.write_text("\n".join(batch) + "\n", encoding="ascii")
    run(TOOLS / "debugfs.exe", image.parent, "-w", "-f", script.name, image.name)
    run(TOOLS / "e2fsck.exe", image.parent, "-fn", image.name)


def sign_apex(
    original: bytes, payload: Path, output: Path, keys: Path, *, partition_size: int = PAYLOAD_SIGNED_BYTES
) -> Path:
    """Build a factory APEX with ROM development keys and both signatures."""
    avb_key = keys / "avb.pem"
    cert = keys / "container.x509.pem"
    container_key = keys / "container.pk8"
    keys.mkdir(exist_ok=True)
    if not avb_key.is_file():
        run("openssl", keys, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:4096", "-out", avb_key.name)
    if cert.exists() != container_key.exists():
        raise ValueError("Incomplete ROM container key pair")
    if not cert.is_file():
        config = keys / "openssl.cnf"
        config.write_text("[req]\ndistinguished_name=subject\n[subject]\nCN=VRX ROM XR module\n", encoding="ascii")
        run("openssl", keys, "req", "-config", config.name, "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650",
            "-subj", "/CN=VRX ROM XR module/", "-keyout", "container.pem", "-out", cert.name)
        run("openssl", keys, "pkcs8", "-topk8", "-nocrypt", "-in", "container.pem", "-outform", "DER",
            "-out", container_key.name)
        (keys / "container.pem").unlink()
    if not all(path.is_file() for path in (avb_key, cert, container_key)):
        raise ValueError("Incomplete ROM development keys")

    run(sys.executable, output, str(AVB_TOOL), "add_hashtree_footer", "--image", payload.name,
        "--partition_size", str(partition_size), "--algorithm", "SHA256_RSA4096", "--key", str(avb_key),
        "--hash_algorithm", "sha256", "--salt", sha256(payload), "--do_not_generate_fec",
        "--prop", "apex.key:vrx-quest-v74-xr")
    run(sys.executable, output, str(AVB_TOOL), "verify_image",
        "--image", payload.name, "--key", str(avb_key))
    pubkey = output / "apex_pubkey"
    run(sys.executable, output, str(AVB_TOOL), "extract_public_key", "--key", str(avb_key), "--output", pubkey.name)

    unsigned = output / "unsigned.apex"
    aligned = output / "aligned.apex"
    signed = output / Path(APEX).name
    with ZipFile(BytesIO(original)) as source, ZipFile(unsigned, "w", ZIP_STORED) as target:
        for name in source.namelist():
            if name.startswith("META-INF/"):
                continue
            if name == "apex_payload.img":
                target.write(payload, name)
            elif name == "apex_pubkey":
                target.write(pubkey, name)
            else:
                target.writestr(name, source.read(name))
    run(BUILD_TOOLS / "zipalign.exe", output, "-f", "4096", unsigned.name, aligned.name)
    signer = BUILD_TOOLS / "lib" / "apksigner.jar"
    run(JAVA, output, "-jar", str(signer), "sign", "--min-sdk-version", "32", "--v1-signing-enabled", "false",
        "--v2-signing-enabled", "true", "--v3-signing-enabled", "true", "--v4-signing-enabled", "false",
        "--alignment-preserved", "true", "--key", str(container_key), "--cert", str(cert),
        "--out", signed.name, aligned.name)
    run(JAVA, output, "-jar", str(signer), "verify", "--min-sdk-version", "32", "--verbose", signed.name)
    run(BUILD_TOOLS / "zipalign.exe", output, "-c", "4096", signed.name)
    with ZipFile(signed) as archive:
        if (archive.getinfo("apex_payload.img").compress_type != ZIP_STORED
                or hash_bytes(archive.read("apex_payload.img")).hexdigest() != sha256(payload)
                or archive.read("apex_pubkey") != pubkey.read_bytes()):
            raise ValueError("Signed APEX payload mismatch")
    unsigned.unlink()
    aligned.unlink()
    return signed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--keep-current-profile", action="store_true",
                        help="Reproduce the v9 diagnostic for missing Quest profiles")
    parser.add_argument("--stock-boost-policy", action="store_true",
                        help="Reproduce the v10 diagnostic for the Quest-only boost path")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(HERE) or output.exists():
        parser.error("Specify a new output directory under the ROM project")
    if args.stock_boost_policy and not args.keep_current_profile:
        parser.error("--stock-boost-policy requires --keep-current-profile")

    v7_record = json.loads((V7 / "build.json").read_text(encoding="utf-8"))
    baseline = V7 / v7_record["image"]
    previous_dir = V7
    if args.keep_current_profile:
        previous_dir = V8
    if args.stock_boost_policy:
        previous_dir = V9
    previous = json.loads((previous_dir / "build.json").read_text(encoding="utf-8"))
    rollback = previous_dir / previous["image"]
    if (sha256(baseline) != v7_record["sha256"] or sha256(rollback) != previous["sha256"]
            or sha256(AVB_TOOL) != AVB_TOOL_SHA256):
        raise ValueError("Unexpected baseline ODM, rollback ODM or avbtool")
    v7_data = baseline.read_bytes()
    v7 = Volume(BufferedReader(BytesIO(v7_data)))
    apex_bytes = file_bytes(v7, APEX)
    if hash_bytes(apex_bytes).hexdigest() != APEX_SHA256:
        raise ValueError("Unexpected original APEX")
    with ZipFile(BytesIO(apex_bytes)) as module:
        payload_bytes = module.read("apex_payload.img")
    original_payload = Volume(BufferedReader(BytesIO(payload_bytes)))
    apk = file_bytes(original_payload, APK)
    with ZipFile(BytesIO(apk)) as driver:
        original_library = driver.read(f"lib/arm64-v8a/{LIBRARY}")
    adapted = adapt_runtime(original_library, args.keep_current_profile, args.stock_boost_policy)

    output.mkdir()
    native = output / LIBRARY
    native.write_bytes(adapted)
    payload = output / "apex_payload.img"
    entries = _tree(original_payload)
    # The donor has only seven free blocks and shared extents. Recreate ext4 so
    # the original files and the extra library can have independent extents.
    recreate_filesystem(original_payload, entries, output, payload, PAYLOAD_FS_BYTES)
    dir_attrs = metadata(original_payload.inode_at(APP))
    lib_attrs = metadata(original_payload.inode_at("/lib64/libc++_shared.so"))
    batch = []
    for path in (f"{APP}/lib", f"{APP}/lib/arm64"):
        batch.append(f"mkdir {path}")
        _metadata_commands(batch, output, path, dir_attrs)
        entries[path] = ("directory", dir_attrs)
    install_commands(batch, native, ROM_LIBRARY, lib_attrs)
    entries[ROM_LIBRARY] = ("file", lib_attrs, sha256(native))
    write_files(payload, batch)
    with payload.open("rb") as stream:
        volume = Volume(stream)
        if _tree(volume) != entries or file_bytes(volume, APK) != apk:
            raise ValueError("Existing APEX files or the original APK changed")
    signed = sign_apex(apex_bytes, payload, output, HERE / "runtime_rom_dev_keys")

    odm = output / "odm.img"
    grow_image(v7_data, odm, ODM_BYTES)
    apex_attrs = metadata(v7.inode_at(APEX))
    batch = [f"rm {APEX}"]
    install_commands(batch, signed, APEX, apex_attrs)
    write_files(odm, batch)
    expected = _tree(v7) | {APEX: ("file", apex_attrs, sha256(signed))}
    with odm.open("rb") as stream:
        if _tree(Volume(stream)) != expected:
            raise ValueError("Unexpected change outside the XR APEX in ODM")

    manifest = {
        "status": "locally_verified_runtime_rom",
        "partition": "odm_b",
        "image": odm.name,
        "bytes": odm.stat().st_size,
        "sha256": sha256(odm),
        "previous_image": str(rollback.relative_to(HERE)),
        "previous_bytes": rollback.stat().st_size,
        "previous_sha256": previous["sha256"],
        "apex_sha256": sha256(signed),
        "vrdriver_original_apk_sha256": hash_bytes(apk).hexdigest(),
        "vrdriver_external_arm64_library": ROM_LIBRARY,
        "vrdriver_external_arm64_sha256": sha256(native),
        "change": "Original missing-profile branch selects the existing disabled governor return",
        "native_branch": hex(MISSING_PROFILE),
        "device_checks_pending": ["Factory APEX activation", "VrDriver native library path", "OpenXR session and first frame"],
    }
    if args.keep_current_profile:
        manifest["status"] = "diagnostic_runtime_image_without_vrx_performance_backend"
        manifest["missing_profile_selector"] = {
            "address": hex(PROFILE_SELECTOR_FATAL),
            "behavior": "Keep the current profile so the caller skips applying a new profile",
        }
    if args.stock_boost_policy:
        manifest["unknown_quest_model_boost"] = {
            "address": hex(BOOST_UNSUPPORTED),
            "behavior": "Keep thermal handling and take the existing no-extra-boost path",
        }
    (output / "build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
