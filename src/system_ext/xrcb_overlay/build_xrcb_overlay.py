"""Recompile and sign the VRX XRCB package-visibility resource overlay locally."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE.parent / "native_services"), str(ROOT / "toolchain/local/python-ext4")]
from build_system_ext_native import member, sha_file, verify

SOURCE = ROOT / "inputs/quest_pro_v74/partitions/quest_system.img"
SOURCE_PIN = "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf"
TOOLS = {
    "build-tools/35.0.0/aapt2.exe": "cbfe5deda5f7074ce47b6f33818b456ee8046a076a11af13e29c837d3c80c564",
    "build-tools/35.0.0/lib/apksigner.jar": "00ef9948f843fe395d2440ae3ef41405b8040a6d5d46493bd1902ac0ee6deae7",
    "jdk17tmp/jdk-17.0.20.1+1/bin/java.exe": "6db7759259dc79800c5c6014f0ec68961a1fe69c36bb9b2a15a42c3b0c413f6a",
    "platforms/android-32/android.jar": "173d24a7b972769008d3c789073c21b3be6a8ecdbf946bacb9ef261b70fdfa54",
}
OVERLAY_APK = "overlay/VrxXrcbPackageVisibility.apk"
PINS = {OVERLAY_APK: "5dad348a0114ef479701003da1c6966bdaea50e027c9b5bcefcf6cf8712620cc"}


def run(tool: Path, staging: Path, *args: str) -> None:
    """Run only the local pinned compiler and signer."""
    subprocess.run([tool, *args], check=True, cwd=staging, capture_output=True)


def build_visibility_overlay(staging: Path, keystore: Path, sdk: Path) -> list[str]:
    """Append XRCB to the donor's existing list of visible system packages."""
    framework = staging / "framework-res.apk"
    framework.write_bytes(member(SOURCE, "/system/framework/framework-res.apk"))
    build_tools = sdk / "build-tools/35.0.0"
    java = sdk / "jdk17tmp/jdk-17.0.20.1+1/bin/java.exe"
    aapt2 = build_tools / "aapt2.exe"
    resources = subprocess.run(
        [str(aapt2), "dump", "resources", str(framework)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    setting = re.search(
        r"(?m)^ *resource 0x[0-9a-f]+ array/config_forceQueryablePackages\n"
        r" +\(\) \(array\) size=(\d+)\n( +\[[^\]]+\])\n(?= *resource 0x)",
        resources,
    )
    if not setting:
        raise ValueError("Expected one default force-queryable packages array in Quest v74")
    packages = re.findall(r'"([A-Za-z0-9_.]+)"', setting[2])
    if len(packages) != int(setting[1]) or "com.qualcomm.qti.xrcb" in packages:
        raise ValueError("Unexpected contents of the donor package visibility list")
    packages.append("com.qualcomm.qti.xrcb")

    res = staging / "res"
    (res / "values").mkdir(parents=True)
    (res / "xml").mkdir()
    values = "\n".join(f"        <item>{package}</item>" for package in packages)
    (res / "values/arrays.xml").write_text(
        '<resources>\n    <string-array name="vrx_queryable_packages">\n'
        f"{values}\n    </string-array>\n</resources>\n", encoding="utf-8",
    )
    (res / "xml/mapping.xml").write_text(
        '<overlay>\n    <item target="array/config_forceQueryablePackages" '
        'value="@array/vrx_queryable_packages" />\n</overlay>\n', encoding="utf-8",
    )
    (staging / "AndroidManifest.xml").write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"'
        ' package="local.vrx.xrcbvisibility">\n'
        '    <uses-sdk android:minSdkVersion="32" android:targetSdkVersion="32" />\n'
        '    <overlay android:targetPackage="android" android:isStatic="true"'
        ' android:priority="1" android:resourcesMap="@xml/mapping" />\n'
        '    <application android:hasCode="false" />\n'
        '</manifest>\n', encoding="utf-8",
    )
    run(aapt2, staging, "compile", "--dir", "res", "-o", "compiled.zip")
    run(aapt2, staging, "link", "-I", str(sdk / "platforms/android-32/android.jar"),
        "--manifest", "AndroidManifest.xml", "-o", "unsigned.apk", "compiled.zip")
    signer = build_tools / "lib/apksigner.jar"
    run(java, staging, f"-Djava.io.tmpdir={staging}", "-jar", str(signer), "sign", "--ks", str(keystore),
        "--ks-key-alias", "androiddebugkey", "--ks-pass", "pass:android",
        "--key-pass", "pass:android", "--out", Path(OVERLAY_APK).name, "unsigned.apk")
    run(java, staging, f"-Djava.io.tmpdir={staging}", "-jar", str(signer), "verify", Path(OVERLAY_APK).name)
    return packages



def main() -> int:
    """Use the original local Android debug signing identity without exporting it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--debug-keystore", type=Path, default=Path.home() / ".android/debug.keystore")
    args = parser.parse_args()
    dest = args.output_dir.resolve()
    if dest.exists() or not dest.is_relative_to(ROOT / "out"):
        raise ValueError("Choose a fresh output directory under out/")
    sdk = args.sdk_root.resolve()
    keystore = args.debug_keystore.resolve(strict=True)
    for name, pin in TOOLS.items():
        verify(sdk / name, pin)
    verify(SOURCE, SOURCE_PIN)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "out") as work:
        os.environ.update(TEMP=work, TMP=work)
        packages = build_visibility_overlay(Path(work), keystore, sdk)
        apk = (Path(work) / Path(OVERLAY_APK).name).read_bytes()
    pin = sha256(apk).hexdigest()
    if pin != PINS[OVERLAY_APK]:
        raise ValueError(f"Unexpected signed overlay {len(apk)} bytes, {pin}")
    dest.mkdir()
    (dest / "overlay").mkdir()
    (dest / OVERLAY_APK).write_bytes(apk)
    receipt = {
        "scope": "SYSTEM_EXT_B XRCB resource overlay only",
        "sources": {Path(__file__).name: sha_file(Path(__file__))},
        "tools": TOOLS,
        "stock_sha256": SOURCE_PIN,
        "queryable_packages": packages,
        "members": {OVERLAY_APK: {"bytes": len(apk), "sha256": pin}},
    }
    (dest / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(f"Verified XRCB resource overlay: {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
