"""Measure camera link closure without ever loading an Android ELF."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CORE = REPO / "src/system_ext/camera_core_recovery"
LEAF = ("vrx_meta_camera_backend.o", "vrx_meta_camera_frame.o")
API_LIBRARIES = ("libc.so", "libdl.so", "libm.so")
DONOR = {
    "quest_system.img": ("/system/lib64/", (
        "libfmq.so", "liblog.so", "libEGL.so", "libGLESv3.so", "libcamera_metadata.so",
        "android.hardware.camera.provider@2.4.so", "android.hardware.camera.device@3.2.so",
        "android.hardware.graphics.mapper@3.0.so", "libnativewindow.so", "libandroid.so",
    )),
    "quest_system_ext.img": ("/lib64/", ("vendor.oculus.hardware.sensors@1.0.so",)),
}
SENSORS_SHA = "d1d978c27983cf98240554e27acb94a81cf833f434e7be73c8ea70054f0a9265"
NDK_PREFIX = "toolchains/llvm/prebuilt/windows-x86_64/"
NDK_RUNTIME = ("lib/clang/18/lib/linux/libclang_rt.builtins-aarch64-android.a",
               "lib/clang/18/lib/linux/aarch64/libunwind.a")
OUTPUT_NAMES = ("camera-core-combined.o", "libvrx_camera_manager_frame_linktest.so",
                "libvrx_camera_core_full_linktest.so")

def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024*1024), b""):
            h.update(block)
    return h.hexdigest()

def project_path(relative: str) -> Path:
    syntax = PurePosixPath(relative)
    if syntax.is_absolute() or ".." in syntax.parts or "\\" in relative or ":" in relative:
        raise ValueError(f"Expected plain project-relative path: {relative}")
    path = REPO.joinpath(*syntax.parts)
    for parent in (path, *path.parents):
        if parent.is_symlink() or (parent.exists() and
                getattr(parent.lstat(), "st_file_attributes", 0) & 0x400):
            raise ValueError(f"Reparse point not allowed: {parent}")
    return path

def json_at(relative: str):
    return json.loads(project_path(relative).read_text(encoding="utf-8"))

def checked(path: Path, row: dict) -> Path:
    if path.stat().st_size != row["bytes"] or digest(path) != row["sha256"]:
        raise ValueError(f"Locked input differs: {path.name}")
    return path

def elf_type(path: Path, wanted: int) -> dict:
    with path.open("rb") as stream:
        data = stream.read(20)
    if len(data) != 20 or data[:6] != b"\x7fELF\x02\x01" or struct.unpack("<HH", data[16:20]) != (wanted, 183):
        raise ValueError(f"Unexpected ELF type: {path.name}")
    return {"file": path.name, "bytes": path.stat().st_size, "sha256": digest(path),
            "architecture": "AArch64", "type": {1:"relocatable", 3:"shared"}[wanted]}

def symbols(text: str) -> tuple[dict[str,str],set[str]]:
    """Read the nonlocal, named GNU-format rows emitted by LLVM readelf."""
    undefined, defined = {}, set()
    for raw in text.splitlines():
        fields = raw.split()
        if len(fields) < 8 or not re.fullmatch(r"\d+:", fields[0]):
            continue
        name = fields[7].split("@",1)[0]
        if fields[4] not in ("GLOBAL","WEAK","UNIQUE") or not name:
            continue
        if fields[6] == "UND":
            if name not in undefined or fields[4] != "WEAK":
                undefined[name] = fields[4]
        else:
            defined.add(name)
    return undefined, defined

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="fresh output containing new object build and link evidence")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", args.run_id):
        parser.error("run-id must be a short filename component")
    output = project_path(f"out/camera_core_link/{args.run_id}")
    output.mkdir(parents=True, exist_ok=False)
    receipt = {"status":"incomplete","deployable":False,"full_camera_backend_built":False,
               "release":False,"readback_used":False,"factory_calibration_used":False,
               "device_operations":[],"driver_commands":[],"pinned_dependencies":{},
               "scope":"Link diagnostics for recovered 13 units only; no runtime support claim."}
    env = {**os.environ,"TMP":str(output),"TEMP":str(output)}
    def run(argv: list[str], label: str, allow_failure: bool=False):
        proc = subprocess.run(argv,cwd=output,env=env,encoding="utf-8",errors="replace",
                              text=True,capture_output=True,timeout=240)
        (output/f"{label}.stdout.txt").write_text(proc.stdout,encoding="utf-8")
        (output/f"{label}.stderr.txt").write_text(proc.stderr,encoding="utf-8")
        receipt["driver_commands"].append({"label":label,"argv":argv,"exit":proc.returncode})
        if proc.returncode and not allow_failure:
            raise RuntimeError(f"{label} failed: {proc.stderr.strip()}")
        return proc

    try:
        stage = "link-" + args.run_id
        run([sys.executable,"-B",str(CORE/"build_camera_core.py"),"--run-id",stage],"new_objects")
        build_base = f"out/camera_core_recovery/{stage}"
        objects_report = json_at(build_base+"/result.json")
        units = json_at("src/system_ext/camera_core_recovery/source-lock.json")["files"]
        expected = {PurePosixPath(x["path"]).with_suffix(".o").name for x in units
                    if PurePosixPath(x["path"]).suffix in (".cpp",".S")}
        object_map = {x["file"]:x for x in objects_report["objects"]}
        if (objects_report["status"] != "camera_core_objects_compiled_only"
                or objects_report.get("readback_used") or len(object_map)!=13 or set(object_map)!=expected):
            raise ValueError("Unexpected recovered object build receipt")
        objs = {name:checked(project_path(f"{build_base}/{name}"), row)
                for name,row in object_map.items()}
        receipt["objects"] = object_map

        lock = json_at("src/system_ext/controller-local-toolchain-lock.json")
        ndk = lock["ndk"]["root"]
        ndk_rows = {x["path"]:x for x in lock["ndk"]["files"]}
        def ndk_file(name: str) -> Path:
            rel = NDK_PREFIX+name
            path = checked(project_path(ndk+"/"+rel),ndk_rows[rel])
            receipt["pinned_dependencies"][path.name] = {"sha256":ndk_rows[rel]["sha256"],"source":"locked NDK"}
            return path

        lld = ndk_file("bin/ld.lld.exe")
        readelf = ndk_file("bin/llvm-readelf.exe")
        syslibs = [ndk_file("sysroot/usr/lib/aarch64-linux-android/32/"+name) for name in API_LIBRARIES]
        groups = ["--start-group",*[str(ndk_file(x)) for x in NDK_RUNTIME],"--end-group"]
        vndk = {}
        for name in ("libc++.so","libhidlbase.so","libcutils.so","libutils.so","libbase.so"):
            p = project_path(lock["vndk"]["root"]+"/"+name)
            d = lock["vndk"]["files"][name]
            if digest(p) != d:
                raise ValueError("VNDK digest mismatch: "+name)
            vndk[name] = p
            receipt["pinned_dependencies"][name] = {"sha256":d,"source":"locked GSI VNDK30 link-only"}

        combined = output/OUTPUT_NAMES[0]
        run([str(lld),"-m","aarch64linux","-r","-o",str(combined),*map(str,objs.values())],"combine")
        receipt["combined"] = elf_type(combined,1)
        source_refs = {}
        for name, path in objs.items():
            und,_ = symbols(run([str(readelf),"-sW",str(path)],"symbols_"+path.stem).stdout)
            for sym in und:
                source_refs.setdefault(sym,[]).append(name)
        combined_undefined,combined_defined=symbols(
            run([str(readelf),"-sW",str(combined)],"combined_symbols").stdout)
        resolved = sorted(combined_defined & source_refs.keys())
        receipt["internal_resolved_count"] = len(resolved)
        receipt["internal_resolved_symbols"] = resolved
        receipt["combined_undefined_count"] = len(combined_undefined)

        leaf = output/OUTPUT_NAMES[1]
        link_prefix = [str(lld),"-m","aarch64linux","-shared","--no-undefined","--no-demangle",
                       "--as-needed","--error-limit=0"]
        run([*link_prefix,"-soname",leaf.name,"-o",str(leaf),
             *[str(objs[x]) for x in LEAF],str(vndk["libc++.so"]),*map(str,syslibs),*groups],
             "leaf_strict_link")
        receipt["leaf"] = elf_type(leaf,3)
        dtext = run([str(readelf),"-d",str(leaf)],"leaf_dynamic").stdout
        receipt["leaf"]["needed"] = re.findall(r"\(NEEDED\).*?\[([^\]]+)\]",dtext)
        receipt["leaf"]["scope"] = "link-only manager/frame subset; runtime dlopen target not invoked"

        stock_lock={x["path"]:x for x in json_at("manifests/local-inputs.lock.json")["items"]}
        reader = project_path(lock["reader"]["root"])
        sys.path.insert(0,str(reader))
        from ext4 import Volume, File
        link_dir = output/"stock_link_only"
        link_dir.mkdir()
        stock=[]
        for filename,(prefix,names) in DONOR.items():
            rel = "inputs/blobs/quest_pro_v74/"+filename
            locked = stock_lock[rel]
            if locked["kind"]!="quest_pro_v74_stock":
                raise ValueError("Unexpected stock input kind")
            image = checked(project_path(rel),locked)
            with image.open("rb") as f:
                vol=Volume(f)
                for name in names:
                    inode = vol.inode_at(prefix+name)
                    if not isinstance(inode,File):
                        raise ValueError("Stock dependency is not a regular file")
                    path = link_dir/name
                    with inode.open("rb") as s:
                        data=s.read(16*1024*1024+1)
                    if len(data)>16*1024*1024:
                        raise ValueError("Stock dependency exceeds cap")
                    path.write_bytes(data)
                    proof=elf_type(path,3)
                    if name.startswith("vendor.oculus.hardware.sensors") and proof["sha256"]!=SENSORS_SHA:
                        raise ValueError("Unexpected original v74 HIDL sensor transport")
                    stock.append(path)
                    receipt["pinned_dependencies"][name]={"sha256":proof["sha256"],
                        "source":filename+":"+prefix+name,"image_sha256":locked["sha256"]}

        full = output/OUTPUT_NAMES[2]
        attempt=run([*link_prefix,"-soname",full.name,"-o",str(full),str(combined),
                     *map(str,stock),*map(str,vndk.values()),*map(str,syslibs),*groups],
                    "full_core_strict_link",allow_failure=True)
        missing=sorted(set(re.findall(r"^ld\.lld(?:\.exe)?: error: undefined symbol: (\S+)",
                                      attempt.stderr,re.MULTILINE)))
        if attempt.returncode:
            if full.exists() or not missing or any(x not in combined_undefined for x in missing):
                raise ValueError("Unexpected strict-link failure; inspect saved linker diagnostic")
            receipt["missing_strong_symbols"] = [
                {"name":name,"requesting_objects":source_refs.get(name,[]),
                 "provider_candidate": ("historical vrx_qvr_camera.cpp (not included; runtime loader needs review)"
                    if name.startswith(("_ZN3vrx","_ZNK3vrx")) and
                        ("QvrCamera" in name or "QvrCapture" in name) else "unresolved")}
                for name in missing]
            receipt["status"]="leaf_strict_link_passed_full_core_blocked"
            print(f"PASS manager/frame strict link. Full recovered core lacks {len(missing)} strong symbols.")
            return 2

        receipt["full_core_artifact"]=elf_type(full,3)
        receipt["missing_strong_symbols"]=[]
        receipt["status"]="core_strict_link_passed_not_full_backend"
        print("PASS strict link for recovered core only; not complete backend.")
        return 0
    finally:
        (output/"verification.json").write_text(json.dumps(receipt,indent=2)+"\n",encoding="utf-8")

if __name__=="__main__":
    raise SystemExit(main())
