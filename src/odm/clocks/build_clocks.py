"""Offline-only V365 clocks provider reconstruction. No ROM or device writes."""
from pathlib import Path, PurePosixPath
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile

def require(data, expected, name):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Hash mismatch: {name}")
    return data

def read(path, expected):
    return require(path.read_bytes(), expected, path.name)

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--run-name", default="clocks-local", help="New directory under out/odm")
a = p.parse_args()
if not re.fullmatch(r"clocks-local(?:-[a-z0-9-]{1,24})?", a.run_name):
    raise ValueError("Use clocks-local, or clocks-local-<lowercase suffix>")
source_dir = Path(__file__).resolve().parent
project = source_dir.parents[2]
root = project / "inputs" / "quest_pro_v74" / "partitions"
local = project / "toolchain" / "local"
tools = local / "controller-r27d/toolchains/llvm/prebuilt/windows-x86_64/bin"
out = project / "out" / "odm" / a.run_name
if not out.resolve().is_relative_to(project):
    raise ValueError("Output resolves outside the source project")
sources = {
    "vrx_clocks_hal.cpp": "aac1f41a4fc2a3aa03a59b6a97462420d206198b68fa0de56a72cd25442d2dfd",
    "vrx_clock_source.cpp": "71052913ea4e3dc286931445bafa858d8a808dd55c351aaa6bbd83eac5ef148e",
    "vrx_clock_source.h": "60b16869cc7083504d4e912492761cbf870777b4e2db0c7a5db6ac57f7653e82",
}
for filename, sha in sources.items():
    read(source_dir / filename, sha)
for filename, sha in {
    "clang++.exe": "b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab",
    "llvm-readelf.exe": "cf388203d30c2b5aa5cb3b274d128ed76c54aeb6f075ab3c3431897abcaf8da3",
    "ld.lld.exe": "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
}.items():
    read(tools / filename, sha)
debugfs = local / "ext4/debugfs.exe"
read(debugfs, "cb2228400b88b60e685d7ca8815b7f3d7773aeb53f2943586545b66568dd745a")

def extract(image, name):
    return subprocess.run(
        [str(debugfs), "-R", f"cat {name}", str(image)],
        check=True, capture_output=True, timeout=90,
    ).stdout

cfg = require(extract(root / "quest_vendor.img", "/etc/powerhint.cfg"),
              "956965f6de7ca777d4c3ea8e594654067ab02e661b2245ecc9fbf20bd6be1603", "Quest clock source config")
def clock_modes(name):
    section = re.search(rb"(?ms)^\[clocks_" + name.encode() + rb"\]\s*$(.*?)(?=^\[|\Z)", cfg)
    if section is None:
        raise ValueError(f"Missing original {name} clock table")
    items = re.findall(rb'(?m)^"VR_MODE_(\d+)"\s*=\s*(\d+)[ \r]*$', section.group(1))
    if not items or [int(index) for index, _ in items] != list(range(len(items))):
        raise ValueError(f"Noncontiguous original {name} clock table")
    return [int(value) for _, value in items]
tables = {name: clock_modes(name) for name in ("cpu", "gpu")}
out.mkdir(parents=True, exist_ok=False)
work = out / "staging"
work.mkdir(exist_ok=False)
declarations = []
for name, units in (("cpu", "khz"), ("gpu", "hz")):
    series = tables[name]
    values = ", ".join(str(v) for v in series)
    declarations.append(f"inline constexpr std::array<int32_t, {len(series)}> quest_{name}_levels_{units}{{{values}}};")
(work / "vrx_clock_levels.h").write_text(
    "#pragma once\n#include <array>\n#include <cstdint>\nnamespace vrx {\n"
    "inline constexpr uint32_t quest_cpu_policy = 4;\n" + "\n".join(declarations) + "\n}\n",
    encoding="ascii",
)
headers = local / "controller-aosp-headers-2df3781.tar.gz"
read(headers, "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab")
include_dirs = (
    "external/libcxx/include",
    "out/soong/.intermediates/system/libhidl/transport/base/1.0/android.hidl.base@1.0_genc++_headers/gen",
    "out/soong/.intermediates/system/libhidl/transport/manager/1.0/android.hidl.manager@1.0_genc++_headers/gen",
    "system/core/libcutils/include", "system/core/libutils/include",
    "system/libbase/include", "system/libfmq/base", "system/libhidl/base/include",
    "system/libhidl/transport/include", "system/libhwbinder/include",
    "system/logging/liblog/include_vndk",
)
prefixes = tuple(f"{part}/" for part in include_dirs)
with tarfile.open(headers, mode="r:gz") as archive:
    for member in archive:
        if not member.isfile() or not member.name.startswith(prefixes):
            continue
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or "\\" in member.name or ":" in member.name:
            raise ValueError(f"Invalid header archive member: {member.name}")
        dest = work.joinpath(*path.parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        original = archive.extractfile(member)
        if original is None:
            raise RuntimeError(f"Missing header archive member: {member.name}")
        with original, dest.open("xb") as f:
            shutil.copyfileobj(original, f)

# VNDK30 inputs are project-local extracts from the pinned original GSI.
vndk_link = local / "controller-vndk30-link"
vndk_libraries = {
    "libhidlbase.so": "7bfbd57ee8afbde1c1be2ff7a710a56afad1e7f4e6501660d8074c8e8493aba5",
    "libutils.so": "8a214952c74211d24913257f9f30dac04609d0a42c047c0f2970975a7d54df56",
    "libc++.so": "c11b1dde676a67cfbc27c8f3c47a5132959e477a12b96f23bb1fb09d66f40dd9",
    "libcutils.so": "0031d87c283735ac3ab2241f5d214d6c460ac9881a02660588b6b912d5537295",
}
for name, sha in vndk_libraries.items():
    (work / name).write_bytes(read(vndk_link / name, sha))
hidl = "vendor.oculus.hardware.clocks@1.0.so"
quest_libraries = {
    "liblog.so": (root / "quest_system.img", "/system/lib64/", "9c79abbe94c7ed4813d9b159cf33bd0a542285fdbd8c6af2baf21d74f83202f3"),
    hidl: (root / "quest_odm.img", "/lib64/", "8526e516f7be39d2212d02039be2ab0a806ee672bd3c4d6d347b573a8a0e2423"),
}
for name, (image, prefix, sha) in quest_libraries.items():
    data = require(extract(image, prefix + name), sha, name)
    (work / name).write_bytes(data)
destination = out / "vrx-clocks-hal"
flags = [argument for folder in include_dirs for argument in ("-isystem", str(work / folder))]
env = os.environ.copy()
env.update(TEMP=str(work), TMP=str(work))
subprocess.run([
    str(tools / "clang++.exe"), "--target=aarch64-linux-android32", "-std=c++20",
    "-O2", "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++", "-nostdlib++",
    "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H", *flags, "-I.", "-L.",
    str(source_dir / "vrx_clock_source.cpp"), str(source_dir / "vrx_clocks_hal.cpp"), f"-l:{hidl}",
    "-lhidlbase", "-lutils", "-lcutils", "-l:libc++.so", "-llog", "-o", str(destination),
], cwd=work, env=env, check=True, timeout=120)
result = subprocess.run(
    [str(tools / "llvm-readelf.exe"), "-h", "-l", "-d", str(destination)],
    check=True, capture_output=True, text=True, timeout=30,
).stdout
needed = re.findall(r"Shared library: \[([^]]+)\]", result)
stack = next((line for line in result.splitlines() if "GNU_STACK" in line), "")
if "AArch64" not in result or "ELF64" not in result or hidl not in needed or " RW " not in stack:
    raise ValueError("Unexpected ABI, HIDL link, or GNU stack flags")
actual = hashlib.sha256(destination.read_bytes()).hexdigest()
expected = "49094ba24d4591cbb15a510437d00afa37baca4c7766b5bdcd19b6506857f710"
record = {
    "status": "byte_exact" if actual == expected else "compiled_not_byte_exact",
    "sha256": actual,
    "bytes": destination.stat().st_size,
    "v365_reference_sha256": expected,
    "architecture": "AArch64 ELF64",
    "needed": needed,
    "clock_modes": {name: len(series) for name, series in tables.items()},
    "factory_driver_observed_this_run": False,
    "device_run": False,
}
(out / "verification.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
print(json.dumps(record, indent=2))
raise SystemExit(0 if expected == actual else 2)