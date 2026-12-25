"""Build the VRX DeviceCert HAL over the board's real Keystore2 hardware."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

from vrx_ext4 import attrs
from vrx_hidl import KEYSTORE_HEADERS, headers
from vrx_native import SOURCE as HARDWARE_SOURCE, ndk
from vrx_sources import PRO, Q2, ROOT


PACKAGE = "vendor.oculus.hardware.devicecert"
ENDPOINT = PACKAGE + "::IDeviceCert"
SERVICE = "vendor.oculus.devicecert-hal-1-0"
BINARY = "/bin/hw/vendor.oculus.hardware.devicecert@1.0-service.kona"
ORIGINAL_BINARY = "/bin/hw/vendor.oculus.hardware.devicecert@1.0-service.kona"
LIBRARY = "/lib64/vendor.oculus.hardware.devicecert@1.0.so"
RC = "/etc/init/vendor.oculus.hardware.devicecert@1.0-service.kona.rc"
MANIFEST = (
    "/etc/vintf/manifest/"
    "vendor.oculus.hardware.devicecert@1.0-service.kona.xml"
)

BINARY_SHA = "646499e367932b597ac7b07754c7b778506e7dbbdbc78e4d5d9cda1ba81cd1d3"
LIBRARY_SHA = "497a1fc66d3010d90bed4550f698e2862b4a8ef1bf40e44dab4856ed1c49a9e3"
RC_SHA = "808708da8358ce53136bc9f13d34c51e858a9629f53182594c697bdecdf16a28"
MANIFEST_SHA = "b9b8a001d71f22a37a0f0c60ce4bb44ec474aae8bf10655838586fe3be14e04c"
SOURCE = ROOT / "src/hardware/vrx_devicecert.cil"
SERVICE_SOURCE = HARDWARE_SOURCE / "vrx_devicecert_service.cpp"
ABI_SOURCE = HARDWARE_SOURCE / "vrx_devicecert_abi.h"
TRANSPORT_LIBRARY = Path(LIBRARY).name

SYSTEM_LIBS = (
    "android.hardware.security.keymint-V1-ndk_platform.so",
    "android.hardware.security.secureclock-V1-ndk_platform.so",
    "android.system.keystore2-V1-ndk_platform.so",
    "libbinder_ndk.so",
    "libc++.so",
    "libcutils.so",
    "libhidlbase.so",
    "liblog.so",
    "libutils.so",
)

EXEC = (0, 2000, 0o100755, b"u:object_r:vrx_devicecert_exec:s0\0")
LIBRARY_METADATA = (0, 0, 0o100644,
                    b"u:object_r:vrx_devicecert_lib:s0\0")
CONTEXTS = {
    "file": [
        (b"/system_ext/bin/hw/vendor.oculus.hardware.devicecert@1.0-service.kona",
         b"vrx_devicecert_exec"),
        (b"/system_ext/lib64/vendor.oculus.hardware.devicecert@1.0.so",
         b"vrx_devicecert_lib"),
        (rb"/persist/certificates(/.*)?", b"vrx_devicecert_persist"),
        (rb"/persist/provisioning(/.*)?", b"vrx_devicecert_persist"),
    ],
    "hwservice": [(ENDPOINT.encode(), b"vrx_devicecert_hwservice")],
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compile_service(work: Path, sources) -> tuple[bytes, dict]:
    """Compile the DeviceCert HIDL server against the locked v74 transports."""
    ndk.verify_local()
    tools = ndk.SDK / ndk.LLVM / "bin"
    includes = headers(sources, work, KEYSTORE_HEADERS)
    for name in SYSTEM_LIBS:
        data = sources.read(PRO, "system", "/system/lib64/" + name)
        (work / name).write_bytes(data)
    transport = sources.read(PRO, "odm", LIBRARY)
    (work / TRANSPORT_LIBRARY).write_bytes(transport)
    binary_path = work / "vrx-devicecert"
    args = [
        tools / "clang++.exe", "--target=aarch64-linux-android32",
        "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-fno-rtti",
        "-nostdinc++", "-nostdlib++",
        "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
        "-fPIE", "-pie",
        "-Wl,--no-undefined,-z,relro,-z,now,--pack-dyn-relocs=none",
        "-I", work, *includes, "-L.",
        SERVICE_SOURCE,
        "-l:" + TRANSPORT_LIBRARY,
        "-l:android.system.keystore2-V1-ndk_platform.so",
        "-l:android.hardware.security.keymint-V1-ndk_platform.so",
        "-l:android.hardware.security.secureclock-V1-ndk_platform.so",
        "-lbinder_ndk", "-lhidlbase", "-lutils", "-lcutils",
        "-l:libc++.so", "-llog", "-ldl", "-lm",
        "-o", binary_path,
    ]
    subprocess.run(
        args, cwd=work, check=True, timeout=300,
        env=dict(os.environ, TMP=str(work), TEMP=str(work), TMPDIR=str(work)))
    binary = binary_path.read_bytes()
    if (binary[:7] != b"\x7fELF\x02\x01\x01" or
            int.from_bytes(binary[18:20], "little") != 183):
        raise ValueError("DeviceCert service is not AArch64 PIE")
    dynamic = subprocess.check_output(
        [tools / "llvm-readelf.exe", "-d", binary_path],
        text=True, errors="replace")
    needed = sorted(
        line.split("[", 1)[1].split("]", 1)[0]
        for line in dynamic.splitlines()
        if "(NEEDED)" in line and "[" in line
    )
    required = {
        TRANSPORT_LIBRARY,
        "android.system.keystore2-V1-ndk_platform.so",
        "android.hardware.security.keymint-V1-ndk_platform.so",
        "libbinder_ndk.so",
    }
    missing = sorted(required.difference(needed))
    if missing:
        raise ValueError("DeviceCert service missing dependencies: " +
                         ", ".join(missing))
    if "libQSEEComAPI.so" in needed:
        raise ValueError("DeviceCert service still binds the incompatible OVRTZ path")
    symbols_text = subprocess.check_output(
        [tools / "llvm-nm.exe", "-D", binary_path],
        text=True, errors="replace")
    if "AServiceManager_checkService" not in symbols_text:
        raise ValueError("DeviceCert service lacks Keystore2 binder lookup")
    source = SERVICE_SOURCE.read_bytes()
    for marker in (
            b"generateRsaKeyPairForCurrentSecureState",
            b"verifyKeyForCurrentSecureState",
            b"sign(", b"storeCertificate", b"createNonce"):
        if marker not in source:
            raise ValueError("DeviceCert service lost required method: " +
                             marker.decode())
    if b"QSEECom_start_app" in source:
        raise ValueError("DeviceCert service still references OVRTZ QSEECom")
    report = {
        "binary": BINARY,
        "bytes": len(binary),
        "sha256": digest(binary),
        "compiler": ndk.NDK,
        "needed": needed,
        "transport_sha256": digest(transport),
        "hardware_key_backend": "android.system.keystore2.IKeystoreService/default",
        "ovrtz_ta_used": False,
    }
    return binary, report


def build_service(fs, sources) -> tuple[bytes, dict]:
    with tempfile.TemporaryDirectory(dir=fs.work, prefix="devicecert-") as temp:
        return compile_service(Path(temp), sources)


def runtime_rc(original: bytes) -> bytes:
    """Keep the cert directory and lazy stanza in the Quest system namespace."""
    old = b" /odm" + ORIGINAL_BINARY.encode()
    new = b" /system_ext" + BINARY.encode()
    if original.count(old) != 1 or original.count(new):
        raise ValueError("Unexpected stock DeviceCert init stanza")
    module = original.replace(old, new)
    mkdir = b"  mkdir /persist/certificates 0755 system system\n"
    restorecon = b"  restorecon_recursive /persist/certificates\n"
    if module.count(mkdir) != 1 or module.count(restorecon):
        raise ValueError("Unexpected DeviceCert certificate directory stanza")
    module = module.replace(mkdir, mkdir + restorecon)
    class_line = b"\n  class hal\n"
    if module.count(class_line) != 1 or b"\n  disabled\n" in module:
        raise ValueError("Unexpected stock DeviceCert service class")
    return module.replace(class_line, class_line + b"  disabled\n")


def install_manifest(fs, sources) -> dict:
    """Declare the vendor HIDL interface in the vendor VINTF manifest set."""
    manifest = sources.read(PRO, "odm", MANIFEST)
    if digest(manifest) != MANIFEST_SHA:
        raise ValueError("Locked DeviceCert VINTF input changed")
    fs.write(MANIFEST, manifest,
             attrs(fs.volume.inode_at("/etc/vintf/manifest/power.xml")))
    return {
        "manifest": MANIFEST,
        "manifest_sha256": digest(manifest),
        "owner": "vendor",
        "endpoint": ENDPOINT + "/default",
    }


def verify_manifest(fs, details: dict) -> None:
    recorded = fs.expected.get(MANIFEST)
    if recorded is None or recorded[1] != details["manifest_sha256"]:
        raise ValueError("Installed DeviceCert manifest changed")


def locked_inputs(sources) -> tuple[bytes, bytes, bytes, bytes]:
    original = sources.read(PRO, "odm", ORIGINAL_BINARY)
    library = sources.read(PRO, "odm", LIBRARY)
    rc = sources.read(PRO, "odm", RC)
    manifest = sources.read(PRO, "odm", MANIFEST)
    if (digest(original) != BINARY_SHA or digest(library) != LIBRARY_SHA
            or digest(rc) != RC_SHA or digest(manifest) != MANIFEST_SHA):
        raise ValueError("Locked DeviceCert input changed")
    # Pro and Quest 2 v74 ship the same Kona implementation. Requiring both
    # prevents an unnoticed transport or reference-service substitution.
    if (sources.read(Q2, "odm", ORIGINAL_BINARY) != original
            or sources.read(Q2, "odm", LIBRARY) != library):
        raise ValueError("Quest 2 and Pro DeviceCert inputs diverged")
    return original, library, rc, manifest


def install_system_ext(fs, sources) -> dict:
    original, library, rc, _manifest = locked_inputs(sources)
    binary, build = build_service(fs, sources)
    module = runtime_rc(rc)
    if b"service " + SERVICE.encode() + b" /system_ext" + BINARY.encode() not in module:
        raise ValueError("DeviceCert system_ext init path was not rewritten")
    shared = attrs(fs.volume.inode_at("/lib64/libtrackingengines.so"))
    library_metadata = (shared[0], shared[1], shared[2],
                        b"u:object_r:vrx_devicecert_lib:s0\0")
    fs.write(BINARY, binary, EXEC)
    fs.write(LIBRARY, library, library_metadata)
    fs.write(RC, module, attrs(fs.volume.inode_at("/etc/init/trackingservice.rc")))
    return {
        "source": PRO,
        "also_identical_in": Q2,
        "binary": BINARY,
        "binary_sha256": digest(binary),
        "binary_build": build,
        "original_binary_sha256": digest(original),
        "library": LIBRARY,
        "library_sha256": digest(library),
        "runtime_rc": RC,
        "runtime_rc_sha256": digest(module),
        "policy_source": "src/hardware/vrx_devicecert.cil",
        "manifest_owner": "vendor",
        "endpoint": ENDPOINT + "/default",
        "hardware_key_backend": build["hardware_key_backend"],
        "ovrtz_ta_used": False,
        "registration_verified": False,
        "attestation_verified": False,
        "hardware_identity_preserved": True,
    }


def verify(fs, details: dict) -> None:
    """Check the staged system_ext edits against the build report."""
    expected = [
        (BINARY, details["binary_sha256"], EXEC),
        (LIBRARY, details["library_sha256"], None),
        (RC, details["runtime_rc_sha256"], None),
    ]
    for path, wanted, metadata in expected:
        recorded = fs.expected.get(path)
        if recorded is None or recorded[1] != wanted:
            raise ValueError("Installed DeviceCert file changed: " + path)
        if metadata is not None and recorded[0] != metadata:
            raise ValueError("Invalid DeviceCert executable metadata")
    for kind in CONTEXTS:
        path = "/etc/selinux/system_ext_" + kind + "_contexts"
        if path not in fs.expected:
            raise ValueError("DeviceCert context file was not staged")
    if "/etc/selinux/system_ext_sepolicy.cil" not in fs.expected:
        raise ValueError("DeviceCert policy was not staged")


def inspect(fs, sources) -> dict:
    """Verify the assembled system_ext/service boundary without accepting duplicates."""
    from vrx_vintf import manifests

    def read(part: str, path: str) -> bytes:
        return fs.read("", part, path)

    _original, library, rc, manifest = locked_inputs(sources)
    module = runtime_rc(rc)
    with tempfile.TemporaryDirectory(dir=fs.work, prefix="devicecert-inspect-") as temp:
        binary, build = compile_service(Path(temp), sources)
    if (read("system_ext", BINARY) != binary
            or read("system_ext", LIBRARY) != library
            or read("system_ext", RC) != module
            or read("vendor", MANIFEST) != manifest):
        raise ValueError("DeviceCert compiled payload differs from current sources")

    volume = fs.volume("", "system_ext")
    if attrs(volume.inode_at(BINARY)) != EXEC:
        raise ValueError("Invalid DeviceCert executable metadata")
    if attrs(volume.inode_at(LIBRARY)) != LIBRARY_METADATA:
        raise ValueError("Invalid DeviceCert library metadata")

    # The platform-private service must not be duplicated into the VNDK 30
    # vendor namespace. The board's original vendor QSEECom library remains.
    vendor = fs.volume("", "vendor")
    for path in (BINARY, LIBRARY, RC):
        try:
            vendor.inode_at(path)
        except FileNotFoundError:
            continue
        raise ValueError("DeviceCert vendor duplicate: " + path)
    for kind in CONTEXTS:
        vendor_contexts = read("vendor", "/etc/selinux/vendor_" + kind + "_contexts")
        if b"devicecert" in vendor_contexts.lower():
            raise ValueError("DeviceCert context leaked into vendor_" + kind)
    if b"vrx_devicecert" in read("vendor", "/etc/selinux/vendor_sepolicy.cil"):
        raise ValueError("DeviceCert policy leaked into vendor")

    base = "/etc/selinux/system_ext_"
    for kind, rules in CONTEXTS.items():
        lines = read("system_ext", base + kind + "_contexts").splitlines()
        for key, label in rules:
            matches = [line.split() for line in lines if line.split()[:1] == [key]]
            if matches != [[key, b"u:object_r:" + label + b":s0"]]:
                raise ValueError("Conflicting DeviceCert context for " + key.decode())
    if read("system_ext", base + "sepolicy.cil").count(SOURCE.read_bytes()) != 1:
        raise ValueError("DeviceCert policy missing or changed")

    providers = []
    for part in ("system_ext", "vendor", "odm", "product"):
        for root in manifests(fs, part):
            for hal in root.findall("hal"):
                if hal.findtext("name") != PACKAGE:
                    continue
                offers = [
                    (i.findtext("name"), n.text)
                    for i in hal.findall("interface")
                    for n in i.findall("instance")
                ]
                if (hal.findtext("transport") == "hwbinder"
                        and hal.findtext("version") == "1.0"
                        and ("IDeviceCert", "default") in offers):
                    providers.append(part)
    if providers != ["vendor"]:
        raise ValueError("DeviceCert manifest owner is ambiguous: " + repr(providers))

    return {
        "provider": ENDPOINT + "/default",
        "service_owner": "system_ext",
        "manifest_owner": "vendor",
        "namespace": "system",
        "binary_sha256": digest(binary),
        "library_sha256": digest(library),
        "hardware_key_backend": build["hardware_key_backend"],
        "needed": build["needed"],
        "vendor_duplicate": False,
        "ovrtz_ta_used": False,
        "registration_verified": False,
        "attestation_verified": False,
        "hardware_identity_preserved": True,
    }
