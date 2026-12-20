"""Build V286 camera and its unchanged V260 service for SYSTEM_EXT allocation replay."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "camera_backend"))
import build_camera_factory_pair as pair

backend = pair.backend
LOCK = "5c45b610564e71a065391dc672cfa5a6d3486764543ca794d3c6a8846ddf9fb8"
TARGETS = {
    "V286": "cb9c68f5c3b6b2fe175a45c79259ebce8f5dd5358836c1fdd29af57ee9b05e77",
    "V260": "f360abcda3c97c1a0c15a529cfce0e8477b8f40e1e496bafe659392278fcc8d5",
}


def sources() -> dict[str, Path]:
    """Use only ordinary sources with the historical production build's exact hashes."""
    manifest = backend.verified(HERE / "sources.lock.json", LOCK)
    records = backend.load(manifest)["sources"]
    result = {}
    for name, row in records.items():
        path = (HERE.parent / row["source"]).resolve(strict=True)
        if (path.parent not in (HERE, backend.HERE / "sources") or path.name != name
                or path.suffix not in (".cpp", ".h", ".S") or name in (backend.CAL_HEADER, pair.pose.NAME)):
            raise ValueError("Unexpected source")
        result[name] = backend.verified(path, row["sha256"])
    if len(result) != 37:
        raise ValueError("Wrong V286 source count")
    return result


def compile_pair(private: Path, inputs: dict[str, Path]) -> dict[str, bytes]:
    """Preserve the V286 link order and keep calibration local to this invocation."""
    backend.owner_only(private)
    core = backend.core_module()
    toolchain = backend.load(HERE.parent / "controller-local-toolchain-lock.json")["ndk"]
    ndk = core.confined(pair.ROOT / toolchain["root"])
    for row in toolchain["files"]:
        backend.verified(core.confined(ndk / row["path"]), row["sha256"])
    llvm = ndk / "toolchains/llvm/prebuilt/windows-x86_64"
    clang = llvm / "bin/clang++.exe"
    for name, pin in backend.load(backend.HERE / "build2-ordinary-lock.json")["driver_runtime"].items():
        backend.verified(llvm / "sysroot/usr/lib/aarch64-linux-android/32" / name, pin)
    src, stage = private / "source", private / "stage"
    src.mkdir()
    for name, path in sources().items():
        shutil.copyfile(path, src / name)
    pair.stage_links(inputs, stage)
    backend.stage_private_headers(pair.ROOT / "toolchain/local/controller-aosp-headers-2df3781.tar.gz", stage, core)
    env = dict(os.environ, TEMP=str(stage), TMP=str(stage), TMPDIR=str(stage))

    def invoke(*flags: str | Path) -> None:
        result = subprocess.run([clang, *flags], cwd=stage, env=env, capture_output=True, timeout=300)
        if result.returncode:
            # Compiler diagnostics can contain private header text.
            raise ValueError(f"V286 compiler returned {result.returncode}, errors: {result.stderr.count(b'error:')}")

    common = ["--target=aarch64-linux-android32", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror",
              "-fno-rtti", "-nostdinc++", "-nostdlib++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
              f"-ffile-prefix-map={src}=/vrx-rom", f"-ffile-prefix-map={stage}=/vrx-build",
              *[flag for path in core.PREFIXES for flag in ("-isystem", str(stage / path))], "-L."]
    bridge = stage / "image_buffer_factory.o"
    invoke("--target=aarch64-linux-android32", "-c", src / backend.ASSEMBLY, "-o", bridge)
    units = [src / (name + ".cpp") for name in backend.ORDER[:15]]
    units.insert(3, bridge)
    lib = private / backend.TARGET
    invoke(*common, *units, "-l:libc++.so", "-lhidlbase", "-lutils", "-lcutils", "-lfmq", "-llog",
           "-l:vendor.oculus.hardware.sensors@1.0.so", "-l:android.hardware.camera.provider@2.4.so",
           "-l:android.hardware.camera.device@3.2.so", "-lcamera_metadata", "-ldl", "-shared", "-fPIC",
           "-Wl,--no-undefined", "-Wl,-soname,libvrx_meta_camera_backend.so", "-o", lib)
    backend.verified(lib, TARGETS["V286"])
    pair.stage_headers(inputs["persist"], stage)
    catalog = backend.verified(backend.HERE / "catalog/vrx_meta_camera_mux_catalog.h", pair.service.CATALOG_SHA256)
    shutil.copyfile(catalog, stage / catalog.name)
    exe = private / pair.service.TARGET
    invoke(*common, src / "vrx_meta_camera_service.cpp", "-I", stage, "-I", src,
           f"-L{private}", "-lvrx_meta_camera_backend", "-l:libc++.so", "-lhidlbase", "-lutils", "-llog",
           "-l:vendor.oculus.hardware.sensors@1.0.so", "-Wl,--no-undefined", "-o", exe)
    backend.verified(exe, TARGETS["V260"])
    return {"V286": lib.read_bytes(), "V260": exe.read_bytes()}


def build() -> dict[str, bytes]:
    core = backend.core_module()
    inputs = {k: backend.verified(core.confined(pair.BLOBS / n), pin) for k, (n, pin) in pair.SOURCES.items()}
    scratch = pair.ROOT / "out/camera"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aaquest_tmp_", dir=scratch) as temp:
        work = Path(temp) / "private"
        pair.create_private(work)
        return compile_pair(work, inputs)


if __name__ == "__main__":
    print(json.dumps({k: {"bytes": len(v), "sha256": sha256(v).hexdigest()} for k, v in build().items()}))
