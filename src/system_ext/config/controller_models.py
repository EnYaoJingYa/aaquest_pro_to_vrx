"""Build an immutable framework resource overlay for Quest ring controller GLBs."""
from __future__ import annotations

import functools
import json
import sys
import tempfile
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_STORED

import controller_ring as ring
import vrx_controller_geometry as geometry

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent / "pose_gateway"))
import build_pose_gateway as gateway

SDK = ROOT / "toolchain/local/android-sdk"
FRAMEWORK = ROOT / "inputs/quest_pro_v74/filesystem/system/system/framework/framework-res.apk"
# /system/framework/framework-res.apk extracted from the locked Quest Pro v74 SYSTEM.
FRAMEWORK_PIN = "74c6325ef395e9d3ea91c7d2b4cddcb83a550c3c5f5742c68e2c6b1ac9b0a519"
APK = "/overlay/VrxControllerModels.apk"
PROFILES = ("jedi", "lcon", "default")
SIDES = ("left", "right")
MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="local.vrx.controllermodels">
    <uses-sdk android:minSdkVersion="32" android:targetSdkVersion="32"/>
    <overlay android:targetPackage="android" android:isStatic="true"
        android:priority="2" android:resourcesMap="@xml/mapping"/>
    <application android:hasCode="false"/>
</manifest>
"""


def inputs():
    """Only the six ring GLBs requested via Resources.openRawResourceFd."""
    original = FRAMEWORK.read_bytes()
    ring.require(sha256(original).hexdigest() == FRAMEWORK_PIN, "unexpected original resources")
    leds = geometry.ring_vertices(geometry.SCTRL_CONFIG.read_bytes())
    with ZipFile(BytesIO(original)) as assets:
        for side, markers in zip(SIDES, leds, strict=True):
            target = ring.reference(markers)
            for profile in PROFILES:
                key = f"{profile}_{side}_controller_glb"
                yield key, assets.read(f"res/raw/{key}.asset"), target


def package_overlay(work, manifest, mapping, filename):
    """Link a static SYSTEM_EXT overlay with the pinned SDK and project signing identity."""
    lock = gateway.HERE / "toolchain.lock.json"
    gateway._verify(lock, gateway.LOCKS[lock.name])
    for name, pin in json.loads(lock.read_bytes())["sdk"].items():
        if name.startswith((gateway.JDK, gateway.TOOLS, "platforms/")):
            gateway._verify(SDK / name, pin)
    key, cert = gateway.KEYS / "container.pk8", gateway.KEYS / "container.x509.pem"
    gateway._regular(key)
    gateway._verify(cert, gateway.CERT_SHA)
    xml = work / "res/xml"
    xml.mkdir(parents=True)
    (xml / "mapping.xml").write_text("\n".join(["<overlay>", *mapping, "</overlay>"]), encoding="ascii")
    (work / "AndroidManifest.xml").write_text(manifest, encoding="ascii")
    tools = SDK / gateway.TOOLS
    aapt, align = tools / "aapt2.exe", tools / "zipalign.exe"
    run = functools.partial(gateway._run, work)
    run(aapt, "compile", "--dir", "res", "-o", "models.zip")
    # The v74 setup translations have no default raw resource. Keep the
    # locale-only entries and leave unmatched configurations to the target.
    run(aapt, "link", "-I", SDK / "platforms/android-32/android.jar", "-0", "asset", "--no-resource-removal",
        "--manifest", "AndroidManifest.xml", "-o", "raw.apk", "models.zip")
    run(align, "4", "raw.apk", "aligned.apk")
    signer = (SDK / gateway.JDK / "bin/java.exe", "-XX:-UsePerfData", f"-Duser.home={work}",
              f"-Djava.io.tmpdir={work}", "-jar", tools / "lib/apksigner.jar")
    run(*signer, "sign", "--key", key, "--cert", cert, "--v1-signing-enabled", "false",
        "--out", filename, "aligned.apk", signing=True)
    run(*signer, "verify", filename, signing=True)
    run(align, "-c", "4", filename)
    return (work / filename).read_bytes()


def compile_overlay(work):
    raw = work / "res/raw"
    raw.mkdir(parents=True)
    mapping = []
    for name, original, target in inputs():
        (raw / f"vrx_{name}.asset").write_bytes(ring.register(original, target))
        mapping.append(f'    <item target="raw/{name}" value="@raw/vrx_{name}"/>')
    return package_overlay(work, MANIFEST, mapping, "models.apk")


def stage(work):
    folder = work / "controller-models"
    folder.mkdir()
    compile_overlay(folder)
    (work / "models.label").write_bytes(b"u:object_r:vendor_overlay_file:s0\0")
    return ["cd /overlay", f"write controller-models/models.apk {Path(APK).name}", "cd /",
            f"set_inode_field {APK} uid 0", f"set_inode_field {APK} gid 0",
            f"set_inode_field {APK} mode 0100644", f"ea_set -f models.label {APK} security.selinux"]


def verify(volume, staged=None):
    """Compare the installed APK to a trusted build and refit every installed model."""
    data = volume.inode_at(APK).open().read()
    if staged is None:
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as folder:
            expected = compile_overlay(Path(folder))
    else:
        expected = (staged / "controller-models/models.apk").read_bytes()
    ring.require(data == expected, "installed resource overlay differs from source build")
    report = {}
    with ZipFile(BytesIO(data)) as archive:
        expected_files = {"AndroidManifest.xml", "resources.arsc", "res/xml/mapping.xml"}
        for name, original, target in inputs():
            path = f"res/raw/vrx_{name}.asset"
            expected_files.add(path)
            ring.require(archive.getinfo(path).compress_type == ZIP_STORED, "model needs raw file access")
            report[name] = ring.verify(original, archive.read(path), target)
        ring.require(sorted(archive.namelist()) == sorted(expected_files), "unexpected overlay files")
    return {"sha256": sha256(data).hexdigest(), "framework_sha256": FRAMEWORK_PIN,
            "geometry_sha256": geometry.SCTRL_PIN, "models": report, "runtime_validated": False}
