"""Link the camera service against the backend from the same source build."""
from __future__ import annotations

import argparse
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BACKEND = HERE.parent / "camera_backend"
TARGET = "vrx-meta-camera-service"
SOURCE_SHA256 = "d229ff320a4e5e6da7d2ac0ebd60bcd50a2706736b57176b846834ae9a858c52"
sys.path.insert(0, str(ROOT / "src/system_recovery/camera_catalog"))
import generate_camera_catalog as schedule
STOCK_LIBS = ("liblog.so", "vendor.oculus.hardware.sensors@1.0.so")
GSI_LIBS = ("libc++.so", "libhidlbase.so", "libutils.so")
CRT = ("crtbegin_dynamic.o", "crtend_android.o")


def check_executable(path):
    data = path.read_bytes()
    # ELF64 little-endian, ET_DYN (PIE), EM_AARCH64, dynamic backend dependency.
    if (data[:7] != b"\x7fELF\x02\x01\x01" or data[16:20] != b"\x03\0\xb7\0"
            or b"libvrx_meta_camera_backend.so\0" not in data):
        raise ValueError("Unexpected Android camera executable")


def backend_support():
    spec = spec_from_file_location("build2_offline_backend_support", BACKEND / "build_camera_backend.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def private_pin(support, root, filename, pinname, expected_bytes):
    file = support.local_unlinked(root / filename)
    pin = support.local_unlinked(root / pinname)
    if file.parent != root or pin.parent != root or file.stat().st_size != expected_bytes:
        raise ValueError("Private header path or size mismatch")
    with pin.open("rb") as stream:
        signature = stream.read(65)
    if not re.fullmatch(rb"[0-9a-f]{64}", signature):
        raise ValueError("Invalid private header pin")
    support.verified(file, signature.decode("ascii"))


def fresh_backend(support, root, receipt):
    r = support.local_unlinked(receipt)
    if not r.is_relative_to(root) or r.name != "receipt.json" or not r.parent.name.startswith("backend-"):
        raise ValueError("A fresh backend build receipt under the approved private root is required")
    j = support.load(r)
    identity = j.get("backend")
    if (j.get("mode") != "full_backend" or not j.get("full_backend_built")
        or j.get("source_lock_sha256") != support.digest(BACKEND / "build2-ordinary-lock.json")
        or j.get("commands", {}).get("backend", {}).get("undefined_count") != 0
        or j.get("commands", {}).get("ordinary_assembly", {}).get("exit") != 0
        or j.get("approved_factory_header_used") is not True
        or j.get("readback_used_as_input") is not False or j.get("device_operations") != []
        or j.get("commands", {}).get("backend", {}).get("exit") != 0):
        raise ValueError("Fresh backend receipt is incomplete or used a different source lock")
    binary = support.local_unlinked(r.parent / support.TARGET)
    if support.fmt(binary, 3) != identity:
        raise ValueError("Fresh backend binary differs from its source receipt")
    return binary


def main(argv=None, *, fresh_links=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--private-root", required=True, type=Path)
    p.add_argument("--new-backend-receipt", required=True, type=Path)
    p.add_argument("--run-id", required=True)
    a = p.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", a.run_id):
        p.error("Use a unique simple run identifier")
    try:
        support = backend_support()
        private = support.local_unlinked(a.private_root)
        if not private.is_dir() or (private.is_relative_to(ROOT) and not (
                fresh_links is not None and private.is_relative_to(ROOT / "out/camera"))):
            raise ValueError("Private staging must be outside the source checkout")
        support.owner_only(private)
        selected_backend = fresh_backend(support, private, a.new_backend_receipt)
        private_pin(support, private, "vrx_qvr_camera_factory_calibration.h",
                    "generated_header.sha256", 2446)
        private_pin(support, private, "vrx_qvr_camera_factory_head.h",
                    "generated_head_pose_header.sha256", 501)

        core = support.core_module()
        lock = support.load(BACKEND / "build2-ordinary-lock.json")
        nlock = support.load(HERE.parent / "controller-local-toolchain-lock.json")["ndk"]
        ndk = core.confined(ROOT / nlock["root"])
        npaths = {row["path"]: row for row in nlock["files"]}
        for row in nlock["files"]:
            tool = support.verified(core.confined(ndk / row["path"]), row["sha256"])
            if tool.stat().st_size != row["bytes"]:
                raise ValueError("Locked tool size mismatch")
        for crt in CRT:
            rel = "toolchains/llvm/prebuilt/windows-x86_64/sysroot/usr/lib/aarch64-linux-android/32/" + crt
            if rel not in npaths:
                raise ValueError("Required executable CRT is not in the NDK lock")
        clang = core.confined(ndk / "toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe")
        source = support.verified(core.confined(HERE / "vrx_meta_camera_service.cpp"), SOURCE_SHA256)
        includes = core.confined(BACKEND / "sources")
        for name, pin in lock["ordinary_sources"].items():
            if Path(name).name != name:
                raise ValueError("Invalid pinned source member")
            support.verified(core.confined(includes / name), pin)
        catalog = schedule.current_catalog()
        archive = core.confined(ROOT / "toolchain/local/controller-aosp-headers-2df3781.tar.gz")
        libs = support.link_files(core, lock, STOCK_LIBS, GSI_LIBS, fresh_links)
        result = private / ("service-" + a.run_id)
        result.mkdir(exist_ok=False)
        target = result / TARGET
        with tempfile.TemporaryDirectory(prefix="link-", dir=result) as staged:
            stage = Path(staged)
            support.stage_private_headers(archive, stage, core)
            for name, lib in libs.items():
                shutil.copyfile(lib, stage / name)
            (stage / "vrx_meta_camera_mux_catalog.h").write_bytes(schedule.header_bytes(catalog))
            env = dict(os.environ) | {key: str(stage) for key in ("TMP", "TEMP", "TMPDIR")}
            command = [
                str(clang), "--target=aarch64-linux-android32", "-std=c++20", "-O2",
                "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++", "-nostdlib++",
                "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
                f"-ffile-prefix-map={HERE}=/vrx-rom", f"-ffile-prefix-map={includes}=/vrx-rom",
                f"-ffile-prefix-map={stage}=/vrx-build", f"-ffile-prefix-map={private}=/vrx-build",
                *[value for rel in core.PREFIXES for value in ("-isystem", str(stage / rel))],
                "-L.", str(source), "-I", str(stage), "-I", str(includes), "-I", str(private),
                f"-L{selected_backend.parent}", "-lvrx_meta_camera_backend", "-l:libc++.so",
                "-lhidlbase", "-lutils", "-llog", "-l:vendor.oculus.hardware.sensors@1.0.so",
                "-Wl,--no-undefined", "-o", str(target),
            ]
            run = subprocess.run(command, cwd=stage, env=env, capture_output=True, timeout=240)
            if run.returncode:
                # Diagnostics can echo generated include contents. Do not log them.
                print(json.dumps({"service_link_exit":run.returncode,
                                  "error_count":run.stderr.count(b"error:"),
                                  "undefined_count":run.stderr.count(b"undefined symbol:")}))
                return 2
        check_executable(target)
        schedule.check_embedded(target, catalog)
        actual = support.fmt(target, 3)
        record = {"mode": "standalone_service", "service": actual,
                  "source_sha256": support.digest(source), "catalog_sha256": hashlib.sha256(catalog).hexdigest(),
                  "source_lock_sha256": support.digest(BACKEND / "build2-ordinary-lock.json"),
                  "service_link_exit": run.returncode,
                  "linked_backend_sha256": support.digest(selected_backend), "readback_used_as_input": False,
                  "device_operations": [], "deployment_eligible": False}
        with (result / "receipt.json").open("x", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2)
        print(json.dumps({"service_link_exit": 0, **actual}))
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        print("ERROR: Pinned offline service input, private staging, or build prerequisite did not verify.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
