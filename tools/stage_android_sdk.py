"""Copy the pinned Android build subset or check a relocated copy offline."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import stat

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


# Pin the complete SDK inventory independently of any firmware recipe.
SDK_DIGEST = "55897972bf71f6c0272e5d8d196c0c7f7ada0dfc2760c63c1a5091c686673bd6"


def verify_locks(hashes):
    table = json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode("ascii")
    require(hashlib.sha256(table).hexdigest() == SDK_DIGEST, "SDK lock mismatch")


@lru_cache(maxsize=1)
def verify_local():
    """Verify the immutable local SDK once per build process."""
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


if __name__ == "__main__":
    main()
