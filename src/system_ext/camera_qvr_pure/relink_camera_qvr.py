"""Compile only pure historical QVR helpers and measure the strict-link closure delta."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
CORE = HERE.parent / "camera_core_recovery"
HELPERS = ("DecodeQvrCameraTiming", "QvrCaptureMonotonic", "SplitQvrCameraY8")

def module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError("Cannot load required project build helper")
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value

def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base-run", required=True, help="successful partial camera linker receipt name")
    p.add_argument("--run-id", required=True, help="fresh output directory name")
    a = p.parse_args()
    for n in (a.base_run,a.run_id):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}",n):
            p.error("run names must be short filename components")
    link = module("camera_link",REPO/"tests/camera_core_link/check_camera_link.py")
    core = module("camera_core",CORE/"build_camera_core.py")
    root = f"out/camera_core_link/{a.base_run}"
    base = link.json_at(root+"/verification.json")
    if base["status"]!="leaf_strict_link_passed_full_core_blocked" or base["readback_used"] \
            or base["factory_calibration_used"] or base["full_camera_backend_built"]:
        raise ValueError("Base receipt is not an accepted partial core link")
    before={v["name"] for v in base["missing_strong_symbols"]}
    if len(before)!=12 or not all(any(h in name for name in before) for h in HELPERS):
        raise ValueError("Unexpected base missing set")
    original = link.checked(link.project_path(root+"/camera-core-combined.o"),base["combined"])
    source = link.project_path("src/system_ext/camera_qvr_pure/vrx_qvr_camera_pure.cpp")
    sl = link.json_at("src/system_ext/camera_qvr_pure/source-lock.json")
    if tuple(u["function"] for u in sl["units"])!=HELPERS or link.digest(source)!=sl["compiled_source_sha256"]:
        raise ValueError("Pure source lock differs")
    core.source_paths()  # Verify the QVR and clock headers against original raw-byte locks.
    output = link.project_path(f"out/camera_qvr_pure/{a.run_id}")
    output.mkdir(parents=True,exist_ok=False)
    env = {**os.environ,"TMP":str(output),"TEMP":str(output)}
    result = {"status":"incomplete","scope":"exact isolated functions; link reduction only",
              "device_access":False,"readback_used":False,"factory_calibration_used":False,
              "full_camera_backend_built":False,"deployable":False,"release":False,
              "base_run":a.base_run,"source_sha256":sl["compiled_source_sha256"],
              "source_provenance":sl,"commands":[]}
    def run(argv, tag, allow_failure=False):
        proc=subprocess.run([str(x) for x in argv],cwd=output,env=env,text=True,capture_output=True,
                            encoding="utf-8",errors="replace",timeout=180)
        (output/f"{tag}.stdout.txt").write_text(proc.stdout,encoding="utf-8")
        (output/f"{tag}.stderr.txt").write_text(proc.stderr,encoding="utf-8")
        result["commands"].append({"label":tag,"exit":proc.returncode})
        if proc.returncode and not allow_failure:
            raise RuntimeError(f"{tag} failed: {proc.stderr}")
        return proc
    try:
        lock=link.json_at("src/system_ext/controller-local-toolchain-lock.json")
        ndk=lock["ndk"]["root"]
        rows={v["path"]:v for v in lock["ndk"]["files"]}
        def ndk_file(name):
            part=link.NDK_PREFIX+name
            return link.checked(link.project_path(ndk+"/"+part),rows[part])
        def pinned(path):
            act=link.digest(path)
            if act!=base["pinned_dependencies"][path.name]["sha256"]:
                raise ValueError("Base-pinned dependency differs: "+path.name)
            return path
        clang=ndk_file("bin/clang++.exe")
        lld=pinned(ndk_file("bin/ld.lld.exe"))
        readelf=pinned(ndk_file("bin/llvm-readelf.exe"))
        nlibs=[pinned(ndk_file("sysroot/usr/lib/aarch64-linux-android/32/"+n)) for n in link.API_LIBRARIES]
        vlibs=[pinned(link.project_path(lock["vndk"]["root"]+"/"+n))
               for n in ("libc++.so","libhidlbase.so","libcutils.so","libutils.so","libbase.so")]
        slibs=[pinned(link.project_path(root+"/stock_link_only/"+n))
               for _,names in link.DONOR.values() for n in names]
        archives=[pinned(ndk_file(n)) for n in link.NDK_RUNTIME]
        headers=output/"headers"
        headers.mkdir()
        core.headers(link.project_path("toolchain/local/controller-aosp-headers-2df3781.tar.gz"),headers)
        inc=[x for prefix in core.PREFIXES for x in ("-isystem",str(headers/prefix))]
        obj=output/"vrx_qvr_camera_pure.o"
        run([clang,"--target=aarch64-linux-android32","-std=c++20","-O2","-Wall","-Wextra","-Werror",
             "-fno-rtti","-nostdinc++","-fPIC","-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
             "-ffile-prefix-map="+str(HERE)+"=/vrx-qvr-pure",
             "-ffile-prefix-map="+str(headers)+"=/vrx-aosp",
             "-I",CORE,*inc,"-c",source,"-o",obj],"compile_three_helpers")
        result["pure_object"]=link.elf_type(obj,1)
        undefined,defined=link.symbols(run([readelf,"-sW",obj],"helper_symbols").stdout)
        resolved=before&defined
        if len(resolved)!=3 or not all(any(h in name for name in resolved) for h in HELPERS):
            raise ValueError("Exact intended helper exports not present")
        result["object_undefined"]=sorted(undefined)
        combined=output/"camera-core-combined-with-pure.o"
        run([lld,"-m","aarch64linux","-r","-o",combined,original,obj],"combine_with_helpers")
        result["combined"]=link.elf_type(combined,1)
        halted=output/"libvrx_camera_pure_full_linktest.so"
        check=run([lld,"-m","aarch64linux","-shared","--no-undefined","--no-demangle",
                   "--as-needed","--error-limit=0","-soname",halted.name,"-o",halted,combined,
                   *slibs,*vlibs,*nlibs,"--start-group",*archives,"--end-group"],
                  "strict_link_after_helpers",allow_failure=True)
        after=set(re.findall(r"^ld\.lld(?:\.exe)?: error: undefined symbol: (\S+)",
                             check.stderr,re.MULTILINE))
        if not check.returncode or halted.exists() or after!=before-resolved or len(after)!=9 \
                or not all("9QvrCamera" in name for name in after):
            raise ValueError("Unexpected full-core link result; see strict linker diagnostic")
        result["resolved_strong_symbols"]=sorted(resolved)
        result["still_missing_strong_symbols"]=sorted(after)
        result["before_count"]=len(before)
        result["after_count"]=len(after)
        result["status"]="three_pure_helpers_linked_nine_qvr_control_symbols_still_missing"
        print("Compiled 3 pure QVR helpers; actual strict-link missing count 12 -> 9.")
        return 2
    finally:
        (output/"verification.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")

if __name__=="__main__":
    raise SystemExit(main())
