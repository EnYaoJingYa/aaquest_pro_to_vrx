"""Copy the pinned Android build subset or check a relocated copy offline."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

ROOT = Path(__file__).absolute().parents[1]
LOCAL = ROOT / "toolchain/local"
SDK = LOCAL / "android-sdk"
RECEIPT = LOCAL / "android-sdk.sha256.json"
JDK = "jdk17tmp/jdk-17.0.20.1+1"
BUILD = "build-tools/35.0.0"
PLATFORM = "platforms/android-32"
NDK = "ndk/27.3.13750724"
LLVM = NDK + "/toolchains/llvm/prebuilt/windows-x86_64"
ARCH = "aarch64-linux-android"
LIB = LLVM + "/sysroot/usr/lib/" + ARCH
BIN = ("clang.exe clang++.exe ld.lld.exe llvm-ar.exe llvm-ranlib.exe llvm-readelf.exe "
       "llvm-objcopy.exe llvm-strip.exe llvm-nm.exe llvm-objdump.exe libwinpthread-1.dll libxml2.dll").split()


def require(ok, message):
    if not ok:
        raise ValueError(str(message))


def long(path):
    return "\\\\?\\" + str(path) if os.name == "nt" else str(path)


def regular(info, path, directory=False):
    check = stat.S_ISDIR if directory else stat.S_ISREG
    require(check(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x441400,
            f"Unsafe or nonlocal path {path}")


def directory(path, create=False):
    for parent in (*reversed(path.parents), path):
        try:
            info = os.lstat(long(parent))
        except FileNotFoundError:
            if not create:
                raise
            os.mkdir(long(parent))
            info = os.lstat(long(parent))
        regular(info, parent, True)


def inventory(root):
    """Descend only into selected trees. No SDK manager, symlinks or other SDKs."""
    directory(root)
    found = {}

    def visit(folder, prefix, recurse=True, select=lambda name: True):
        with os.scandir(long(folder)) as entries:
            for entry in entries:
                if not select(entry.name):
                    continue
                info = entry.stat(follow_symlinks=False)
                is_dir = stat.S_ISDIR(info.st_mode)
                if is_dir and not recurse:
                    continue
                regular(info, entry.path, is_dir)
                require(entry.name.isascii(), "Non-ASCII SDK name")
                name = prefix + "/" + entry.name
                if is_dir:
                    visit(folder / entry.name, name)
                else:
                    found[name] = info.st_size

    def tree(name, recurse=True, select=lambda name: True):
        directory(root / name)
        visit(root / name, name, recurse, select)

    tree(JDK)
    tree(BUILD)
    tree(PLATFORM, False, lambda s: s != "android-stubs-src.jar")
    tree(NDK, False, lambda s: s in {"source.properties", "NOTICE", "NOTICE.toolchain", "package.xml"})
    tree(NDK + "/meta")
    tree(LLVM, False)
    tree(LLVM + "/bin", False, lambda s: s in BIN or s.startswith(
        ("aarch64-linux-android30-clang", "aarch64-linux-android32-clang")))
    tree(LLVM + "/lib/clang/18/include")
    tree(LLVM + "/lib/clang/18/lib/linux", True, lambda s: "aarch64" in s)
    tree(LLVM + "/sysroot/usr/include")
    tree(LIB, True, lambda s: not s.isdigit() or s in {"30", "32"})
    return found


def digest(path, output=None):
    hasher = hashlib.sha256()
    with open(long(path), "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
            if output:
                output.write(chunk)
    return hasher.hexdigest()


def copy_one(source, dest, size):
    src = os.lstat(long(source))
    regular(src, source)
    require(src.st_size == size, source)
    try:
        info = os.lstat(long(dest))
    except FileNotFoundError:
        with open(long(dest), "xb") as output:
            expected = digest(source, output)
        info = os.lstat(long(dest))
    else:
        expected = digest(source)
    regular(info, dest)
    require(info.st_nlink == 1 and info.st_size == size and digest(dest) == expected,
            f"SDK file differs, no overwrite: {dest}")
    return expected


def stage(source):
    require(source.is_absolute() and not str(source).startswith("\\\\") and ".." not in source.parts,
            "Supply an absolute local SDK path")
    require(source != SDK and not source.is_relative_to(SDK) and not SDK.is_relative_to(source),
            "Source and destination overlap")
    files = inventory(source)
    print("Selected", len(files), "files,", sum(files.values()), "bytes", flush=True)
    directory(SDK, True)
    parents = {Path(name).parent for name in files}
    for folder in sorted(parents):
        directory(SDK / folder, True)
    names = sorted(files, key=lambda n: -files[n])

    def copy(name):
        return copy_one(source / name, SDK / name, files[name])

    hashes = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for name, sha in zip(names, pool.map(copy, names)):
            hashes[name] = sha
            if len(hashes) % 1000 == 0:
                print("Checked", len(hashes), flush=True)
    return hashes


def read_file(path):
    directory(path.parent)
    info = os.lstat(long(path))
    regular(info, path)
    require(info.st_nlink == 1, path)
    return path.read_text("utf-8")


def pins():
    """Use recipe data without importing or executing build entry points."""
    ext = ROOT / "src/system_ext"
    gateway = json.loads(read_file(ext / "pose_gateway/toolchain.lock.json"))
    groups = {"gateway": gateway["sdk"]}
    camera = json.loads(read_file(ext / "camera_backend/build2-ordinary-lock.json"))
    groups["camera"] = {LIB + "/32/" + k: v for k, v in camera["driver_runtime"].items()}
    controller = json.loads(read_file(ext / "controller-local-toolchain-lock.json"))
    groups["controller"] = {NDK + "/" + r["path"]: r["sha256"] for r in controller["ndk"]["files"]}
    overlay = json.loads(read_file(ROOT / "src/odm/controller_session/ndk-overlay.lock.json"))
    aliases = {"NOTICE.llvm-prebuilt": LLVM + "/NOTICE", "NOTICE.NDK": NDK + "/NOTICE"}
    groups["session"] = {
        aliases.get(k, (LLVM if k.startswith("sysroot/") else NDK) + "/" + k): v
        for k, v in overlay["files"].items()
    }
    recipe = ast.parse(read_file(ROOT / "recipes/images/odm_apex/build_xr_apex.py"))
    for node in recipe.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in ("NDK_TOOLS", "SDK_TOOLS"):
                prefix = LLVM + "/bin/" if key == "NDK_TOOLS" else ""
                groups[key] = {prefix + k: v for k, v in ast.literal_eval(node.value).items()}
    require("NDK_TOOLS" in groups and "SDK_TOOLS" in groups, "Missing APEX tool pins")
    result = {}
    for group in groups.values():
        for name, sha in group.items():
            require(result.setdefault(name, sha) == sha, "Conflicting SDK locks " + name)
    return result


def verify_locks(hashes):
    expected = pins()
    for name, sha in expected.items():
        require(hashes.get(name) == sha, "Recipe lock mismatch " + name)
    print("Recipe SHA-256 pins matched", len(expected), flush=True)


def verify_local():
    receipt = json.loads(read_file(RECEIPT))
    files = inventory(SDK)
    require(receipt.keys() == files.keys(), "SDK inventory mismatch")

    def check(name):
        path = SDK / name
        info = os.lstat(long(path))
        regular(info, path)
        require(info.st_nlink == 1 and digest(path) == receipt[name], "Local SDK mismatch " + name)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(check, files))
    print("Verified", len(files), "files,", sum(files.values()), "bytes", flush=True)
    verify_locks(receipt)


def smoke():
    """Use a minimal environment with no external JDK, SDK or NDK on PATH."""
    jdk = SDK / JDK
    tools = SDK / BUILD
    llvm = SDK / LLVM / "bin"
    android = SDK / PLATFORM / "android.jar"
    with tempfile.TemporaryDirectory(dir=LOCAL, prefix="sdk-test-") as tmp:
        work = Path(tmp)
        win = os.environ["SystemRoot"]
        env = dict(SystemRoot=win, WINDIR=win, PATH=str(Path(win) / "System32"),
                   JAVA_HOME=str(jdk), ANDROID_HOME=str(SDK), ANDROID_SDK_ROOT=str(SDK),
                   TEMP=tmp, TMP=tmp, TMPDIR=tmp, HOME=tmp, USERPROFILE=tmp)

        def run(*cmd):
            proc = subprocess.run(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
            text = proc.stdout.decode("utf-8", "replace")
            require(proc.returncode == 0, f"{cmd[0]} ({proc.returncode}) {text[:1200]}")
            return text

        java = (jdk / "bin/java.exe", "-XX:-UsePerfData", "-Duser.home=" + tmp)
        print(run(*java, "-version").splitlines()[0], flush=True)
        print(run(jdk / "bin/javac.exe", "-J-XX:-UsePerfData", "-version").strip(), flush=True)
        (work / "Check.java").write_text(
            "class Check { int api() { return android.os.Build.VERSION.SDK_INT; } }\n", "ascii")
        run(jdk / "bin/javac.exe", "-J-XX:-UsePerfData", "--release", "8", "-classpath", android, "Check.java")
        run(*java, "-cp", tools / "lib/d8.jar", "com.android.tools.r8.D8",
            "--min-api", "32", "--lib", android, "Check.class")
        require((work / "classes.dex").read_bytes().startswith(b"dex\n"), "D8 failed")
        print("D8 OK, apksigner", run(*java, "-jar", tools / "lib/apksigner.jar", "version").strip())
        print(run(tools / "aapt2.exe", "version").strip())
        (work / "ICheck.aidl").write_text("interface ICheck { int answer(); }\n", "ascii")
        run(tools / "aidl.exe", "ICheck.aidl", "ICheck.java")
        require((work / "ICheck.java").is_file(), "AIDL failed")
        run(jdk / "bin/jar.exe", "-J-XX:-UsePerfData", "cf", "test.zip", "classes.dex")
        run(tools / "zipalign.exe", "4", "test.zip", "aligned.zip")
        run(tools / "zipalign.exe", "-c", "4", "aligned.zip")
        print("AIDL / zipalign OK", flush=True)
        print(run(llvm / "clang.exe", "--version").splitlines()[0])
        (work / "check.cpp").write_text(
            '#include <string>\n#include <android/log.h>\n'
            'extern "C" int check(const char* p) { std::string s(p); '
            'return __android_log_write(4, "check", s.c_str()); }\n', "ascii")
        for api in ("30", "32"):
            output = "libcheck" + api + ".so"
            run(llvm / "clang++.exe", "--no-default-config", "--target=" + ARCH + api,
                "-std=c++20", "-fPIC", "-shared", "-static-libstdc++", "-Wl,--no-undefined",
                "check.cpp", "-llog", "-landroid", "-o", output)
            require("AArch64" in run(llvm / "llvm-readelf.exe", "-h", output), "Wrong ELF machine")
            run(llvm / "llvm-objcopy.exe", "-O", "binary", "--only-section=.text", output, output + ".bin")
            require((work / (output + ".bin")).stat().st_size > 0, "Empty .text")
            print("AArch64 C++20 compile/link/ELF OK, API", api, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Read-only local Android SDK. Omit for standalone verification.")
    args = parser.parse_args()
    require(str(ROOT).isascii(), "Use an ASCII project path")
    if args.source:
        hashes = stage(args.source)
        verify_locks(hashes)
        if os.path.lexists(RECEIPT):
            require(json.loads(read_file(RECEIPT)) == hashes, "Refusing to change existing receipt")
        else:
            with RECEIPT.open("x", encoding="ascii") as stream:
                json.dump(hashes, stream, indent=2, sort_keys=True)
                stream.write("\n")
    else:
        verify_local()
    smoke()


if __name__ == "__main__":
    main()
