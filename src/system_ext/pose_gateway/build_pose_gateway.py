"""Build and verify the source-only V32 PoseGateway APK for SYSTEM_EXT_B."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "out"
KEYS = ROOT / "inputs/device/rom_runtime_dev_keys"
JDK = "jdk17tmp/jdk-17.0.20.1+1"
NDK = "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64"
TOOLS = "build-tools/35.0.0"
CERT_SHA = "221ee7de12fd99a6fe531d8e5c75e8190a82be7946fd779650e98a26393e0e68"
LOCKS = {
    "sources.lock.json": "c2687b737d56fd7b70c3d6b7bd9008f16d682bec085b076f73ec6e7953ccd747",
    "toolchain.lock.json": "6e478ec9aa4a49e05e725337486d239cc5f95bc6bc258739b6d61adeec48526a",
}
# Original ZIP entry order and local DOS times, independent of the build host clock.
MEMBERS = {
    "classes.dex": (2026, 12, 17, 23, 41, 58),
    "lib/arm64-v8a/libvrx_controller_prediction.so": (2026, 12, 17, 23, 41, 48),
    "lib/arm64-v8a/libvrx_controller_pose_bridge.so": (2026, 12, 17, 23, 41, 54),
}
FLAGS = ("--target=aarch64-linux-android32", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-O2", "-fPIC")


def require(condition: bool, message: str) -> None:
    """Fail before publishing a partial or nonmatching output."""
    if not condition:
        raise ValueError(message)


def digest(path: Path) -> str:
    """Stream a public input or newly built artifact."""
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _regular(path: Path) -> None:
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and not info.st_file_attributes & 0x400
            and path.resolve(strict=True) == path, f"Unexpected input link: {path.name}")


def _verify(path: Path, expected: str) -> None:
    _regular(path)
    actual = digest(path)
    require(actual == expected, f"{path.name} SHA-256 mismatch: {actual}")


def source_hashes() -> dict[str, str]:
    """Verify the complete source set and return project-relative receipt entries."""
    files = {}
    for name, pin in LOCKS.items():
        path = HERE / name
        _verify(path, pin)
        files[path.relative_to(ROOT).as_posix()] = pin
    files[Path(__file__).resolve().relative_to(ROOT).as_posix()] = digest(Path(__file__))
    for name, pin in json.loads((HERE / "sources.lock.json").read_text("utf-8"))["sources"].items():
        _verify(ROOT / name, pin)
        files[name] = pin
    return files


def _output(path: Path) -> Path:
    dest = Path(os.path.abspath(path))
    require(dest.name == "pose-gateway" and dest.parent.parent == OUT / "source_build",
            "Expected out/source_build/<tag>/pose-gateway")
    require(str(dest).isascii(), "Use an ASCII output path")
    require(not os.path.lexists(dest) and dest.resolve() == dest, "Output exists or crosses a link")
    for parent in (dest.parent, dest.parents[1], OUT):
        if parent.exists():
            require(parent.is_dir() and not parent.lstat().st_file_attributes & 0x400, "Invalid output parent")
    return dest


def _run(work: Path, *args: str | Path, signing: bool = False) -> bytes:
    env = {k: v for k, v in os.environ.items() if k.upper() not in {
        "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "JDK_JAVAC_OPTIONS", "CLASSPATH",
        "CPATH", "CPLUS_INCLUDE_PATH", "C_INCLUDE_PATH", "LIBRARY_PATH", "CCC_OVERRIDE_OPTIONS",
    }}
    env.update(TEMP=str(work), TMP=str(work), TMPDIR=str(work), HOME=str(work), USERPROFILE=str(work))
    result = subprocess.run(args, cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    if result.returncode:
        detail = "" if signing else result.stderr.decode("utf-8", "replace")[:900]
        raise ValueError(f"{Path(args[0]).name} failed ({result.returncode}) {detail}")
    return result.stdout


def _headers(work: Path, sdk: Path, compiler: Path, expected: dict) -> None:
    # Clang reports all transitive system headers. Hash their SDK-relative paths and contents.
    deps = _run(work, compiler, *FLAGS, "-I.", "-M", "-MT", "deps", *sorted(p.name for p in work.glob("*.cpp")))
    headers = set()
    for word in deps.decode().replace("\\\r\n", " ").replace("\\\n", " ").split():
        if word == "deps:":
            continue
        path = Path(os.path.normpath(word.replace("\\:", ":")))
        if path.is_absolute():
            headers.add(path.relative_to(sdk).as_posix())
        else:
            require((work / path).resolve().is_relative_to(work) and (work / path).is_file(), "Unexpected header")
    hasher = hashlib.sha256()
    for name in sorted(headers):
        hasher.update(name.encode() + b"\0" + bytes.fromhex(digest(sdk / name)))
    require(expected == {"count": len(headers), "sha256": hasher.hexdigest()}, "NDK header closure mismatch")


def verify_native(data: bytes, name: str) -> None:
    require(len(data) >= 64 and data[:7] == b"\x7fELF\x02\x01\x01"
            and data[16:20] == b"\x03\x00\xb7\x00", "Invalid arm64 bridge: " + name)


def _compile(sdk: Path, work: Path, recipe: dict, tools: dict) -> None:
    for relative, pin in recipe["sources"].items():
        src = ROOT / relative
        dst = work / ("openxr" if "/openxr/" in relative else ".") / src.name
        dst.parent.mkdir(exist_ok=True)
        with dst.open("xb") as stream:
            stream.write(src.read_bytes())
        _verify(dst, pin)

    compiler = sdk / NDK / "bin/clang++.exe"
    _headers(work, sdk, compiler, tools["headers"])
    link = ("-shared", "-static-libstdc++", "-Wl,--no-undefined")
    prediction, bridge = "libvrx_controller_prediction.so", "libvrx_controller_pose_bridge.so"
    _run(work, compiler, *FLAGS, *link, "vrx_controller_prediction.cpp", "-landroid", "-ldl", "-llog", "-o", prediction)
    _run(work, compiler, *FLAGS, *link, "-I.", "vrx_controller_pose_bridge.cpp", "vrx_space_bridge.cpp",
         "vrx_qvr_head.cpp", "-landroid", "-o", bridge)
    for name in (prediction, bridge):
        verify_native((work / name).read_bytes(), name)

    java = sdk / JDK / "bin"
    android = sdk / "platforms/android-32/android.jar"
    classes = work / "classes"
    classes.mkdir()
    _run(work, java / "javac.exe", "-J-XX:-UsePerfData", f"-J-Duser.home={work}", "-encoding", "UTF-8",
         "--release", "8", "-classpath", android, "-d", classes, *recipe["java"])
    _run(work, java / "java.exe", "-XX:-UsePerfData", f"-Duser.home={work}", "-cp", sdk / TOOLS / "lib/d8.jar",
         "com.android.tools.r8.D8", "--min-api", "30", "--lib", android, "--output", work,
         *sorted(classes.rglob("*.class")))


def _package(sdk: Path, work: Path, apk: Path) -> None:
    tools = sdk / TOOLS
    raw, aligned = work / "raw.apk", work / "aligned.apk"
    _run(work, tools / "aapt2.exe", "link", "-I", sdk / "platforms/android-32/android.jar",
         "--manifest", "AndroidManifest.xml", "-o", raw)
    with ZipFile(raw, "a") as archive:
        for name, timestamp in MEMBERS.items():
            path = work / Path(name).name
            info = ZipInfo.from_file(path, name)
            info.date_time = timestamp
            archive.writestr(info, path.read_bytes())
    _run(work, tools / "zipalign.exe", "4", raw, aligned)
    _run(work, tools / "zipalign.exe", "-c", "4", aligned)
    signer = (sdk / JDK / "bin/java.exe", "-XX:-UsePerfData", f"-Duser.home={work}",
              "-jar", tools / "lib/apksigner.jar")
    # Only apksigner opens the existing private signing credential.
    _run(work, *signer, "sign", "--key", KEYS / "container.pk8", "--cert", KEYS / "container.x509.pem",
         "--out", apk, aligned, signing=True)
    _run(work, *signer, "verify", "--verbose", apk, signing=True)
    with ZipFile(apk) as package:
        require(package.testzip() is None, "Damaged signed APK")
        for name in MEMBERS:
            require(hashlib.sha256(package.read(name)).hexdigest() == digest(work / Path(name).name),
                    "Signed APK differs from compiled member: " + name)


def build(sdk: Path, output: Path) -> dict:
    """Compile in a fresh ignored directory, then publish the APK and receipt together."""
    dest = _output(output)
    sources = source_hashes()
    recipe = json.loads((HERE / "sources.lock.json").read_text("utf-8"))
    tools = json.loads((HERE / "toolchain.lock.json").read_text("utf-8"))
    _regular(KEYS / "container.pk8")
    _verify(KEYS / "container.x509.pem", CERT_SHA)
    for name, pin in tools["sdk"].items():
        _verify(sdk / name, pin)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT, prefix="pg32-") as folder:
        work = Path(folder)
        _compile(sdk, work, recipe, tools)
        apk = work / "pose-gateway.apk"
        _package(sdk, work, apk)
        require(source_hashes() == sources, "Source changed during build")
        report = {
            "status": "pose_gateway_built", "sha256": digest(apk), "bytes": apk.stat().st_size,
            "artifact": apk.name, "package": recipe["package"], "version_code": recipe["version_code"],
            "version_name": recipe["version_name"], "sources": sources,
            "members": {name: digest(work / Path(name).name) for name in MEMBERS},
            "readback_used_as_build_input": False, "historical_binary_used_as_build_input": False,
            "device_access": False, "signature_verified": True,
        }
        ready = work / "ready"
        ready.mkdir()
        apk.rename(ready / apk.name)
        (ready / "receipt.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        ready.rename(dest)
    return report


def main() -> int:
    """Run one standalone build, without invoking an image recipe."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = build(args.sdk_root.resolve(strict=True), args.output_dir)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"PoseGateway build rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
