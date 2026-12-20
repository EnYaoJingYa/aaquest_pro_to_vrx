"""Rebuild only the ordinary Build2 camera backend, offline on Windows."""
from __future__ import annotations
import argparse, hashlib, importlib.util, json, os, re, shutil, struct, subprocess, tarfile
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CORE = HERE.parent / "camera_core_recovery" / "build_camera_core.py"
TARGET = "libvrx_meta_camera_backend.so"
CAL_HEADER = "vrx_qvr_camera_factory_calibration.h"
STOCK = ROOT / "toolchain/local/camera-build2-stock-link-only"
VNDK = ROOT / "toolchain/local/controller-vndk30-link"
EXPECTED = "a86b3c89b19dd921c1e8321cece0a8fcd5c3bffad54038f84d472d272029161e"
ORDER = ("vrx_meta_camera_backend", "vrx_meta_image_buffer", "vrx_qvr_camera",
         "vrx_meta_camera_stream", "vrx_meta_camera_frame", "vrx_meta_camera_object",
         "vrx_meta_camera_metadata", "vrx_meta_camera_queue", "vrx_meta_fmq_signal",
         "vrx_meta_camera_fmq_source", "vrx_meta_camera_endpoint", "vrx_meta_camera_provider",
         "vrx_meta_camera_calibration", "vrx_meta_camera_platform", "vrx_native_camera_limits",
         "vrx_qxr_color", "vrx_meta_color_bridge", "vrx_gpu_yuv_copy", "vrx_meta_color_endpoint")
INDEPENDENT = ("vrx_meta_camera_calibration", "vrx_meta_camera_platform", "vrx_gpu_yuv_copy")
ASSEMBLY = "vrx_meta_image_buffer_factory.S"
GSI_LIBS = ("libc++.so", "libhidlbase.so", "libutils.so", "libcutils.so")
STOCK_LIBS = ("libfmq.so", "liblog.so", "vendor.oculus.hardware.sensors@1.0.so",
              "android.hardware.camera.provider@2.4.so", "android.hardware.camera.device@3.2.so",
              "libcamera_metadata.so", "libnativewindow.so",
              "android.hardware.graphics.mapper@3.0.so", "libEGL.so", "libGLESv3.so")

def digest(path):
    with Path(path).open("rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
        return h.hexdigest()

def verified(path, sha):
    path = Path(path)
    if not path.is_file() or digest(path) != sha:
        raise ValueError("Missing or mismatched pinned input: " + path.name)
    return path

def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))

def core_module():
    spec = importlib.util.spec_from_file_location("camera_ordinary_core", CORE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def fmt(path, etype):
    with path.open("rb") as f:
        head = f.read(20)
    if head[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<HH", head, 16) != (etype, 183):
        raise ValueError("Unexpected ELF type or architecture")
    return {"bytes": path.stat().st_size, "sha256": digest(path)}

def local_unlinked(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Private input/output requires an absolute, non-traversing path")
    for part in (*reversed(path.parents), path):
        st = part.lstat()
        if part.is_symlink() or getattr(st, "st_file_attributes", 0) & 0x400:
            raise ValueError("Private input/output cannot traverse a reparse point")
    return path.resolve(strict=True)

def owner_only(directory):
    env = os.environ | {"VRX_CHECK_PRIVATE_ACL": str(directory)}
    host = shutil.which("pwsh.exe")
    if host is None or not Path(host).is_absolute():
        raise ValueError("PowerShell 7 ACL verifier is unavailable")
    cmd = r"""
$ErrorActionPreference='Stop'
try {
    $acl=Microsoft.PowerShell.Security\Get-Acl -LiteralPath $env:VRX_CHECK_PRIVATE_ACL
    $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $owner=$acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    $allow=@($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])|Where-Object {
        $_.AccessControlType -eq 'Allow'
    })
    $other=@($allow|Where-Object { $_.IdentityReference.Value -ne $sid })
    if($owner -ne $sid -or !$acl.AreAccessRulesProtected -or !$allow.Count -or $other.Count){exit 3}
} catch {
    if($_.Exception -is [System.UnauthorizedAccessException] -or $_.CategoryInfo.Category -eq 'PermissionDenied'){exit 11}
    if($_.Exception -is [System.Management.Automation.CommandNotFoundException]){exit 10}
    exit 12
}
exit 0
"""
    check = subprocess.run([host, "-NoProfile", "-NonInteractive", "-Command", cmd],
                           env=env, capture_output=True, timeout=15)
    faults = {3:"Private directory does not meet owner-only ACL requirements",
              10:"Installed PowerShell 7 ACL cmdlet is unavailable",
              11:"Windows denied reading the private directory ACL",
              12:"Windows ACL verifier failed before checking the directory"}
    if check.returncode:
        raise ValueError(faults.get(check.returncode,"Unexpected ACL verifier failure"))

def stage_private_headers(archive, stage, common):
    verified(archive,common.HEADER_SHA)
    count=0
    prefixes=tuple(p+"/" for p in common.PREFIXES)
    with tarfile.open(archive,"r:gz") as tf:
        for member in tf:
            if not member.name.startswith(prefixes) or member.isdir(): continue
            rel=PurePosixPath(member.name)
            if (not member.isfile() or rel.is_absolute() or ".." in rel.parts or
                ":" in member.name or "\\" in member.name):
                raise ValueError("Unexpected platform header archive member")
            target=stage.joinpath(*rel.parts)
            if not target.resolve().is_relative_to(stage.resolve()):
                raise ValueError("Platform header escapes private staging")
            target.parent.mkdir(parents=True,exist_ok=True)
            with tf.extractfile(member) as inp,target.open("xb") as dest:
                shutil.copyfileobj(inp,dest)
            count+=1
    return count

def link_files(core, lock, stock, gsi, fresh=None):
    """Use only digest-verified stock link libraries, optionally staged from factory images."""
    result = {}
    for names, base in ((stock, STOCK), (gsi, VNDK)):
        for name in names:
            path = local_unlinked(fresh / name) if fresh is not None else core.confined(base / name)
            result[name] = verified(path, lock["link_libs"][name])
    return result


def main(argv=None, *, fresh_links=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-id", required=True)
    p.add_argument("--compile-independent", action="store_true")
    p.add_argument("--factory-header", type=Path)
    p.add_argument("--factory-header-pin-file", type=Path)
    p.add_argument("--private-output-root", type=Path)
    a = p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", a.run_id):
        p.error("run-id must be a unique simple name")
    if a.compile_independent and (a.factory_header or a.factory_header_pin_file or a.private_output_root):
        p.error("independent mode cannot accept a factory header")
    if not a.compile_independent and not (a.factory_header and a.factory_header_pin_file and a.private_output_root):
        p.error("full mode requires approved local header, pin file, and owner-only output root")
    core = core_module()
    lock = load(HERE / "build2-ordinary-lock.json")
    ndk_lock = load(HERE.parent / "controller-local-toolchain-lock.json")["ndk"]
    ndk = core.confined(ROOT / ndk_lock["root"])
    for row in ndk_lock["files"]:
        verified(core.confined(ndk / row["path"]), row["sha256"])
    clang = core.confined(ndk / "toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe")
    if not a.compile_independent:
        crt = ndk / "toolchains/llvm/prebuilt/windows-x86_64/sysroot/usr/lib/aarch64-linux-android/32"
        if set(lock["driver_runtime"]) != {"crtbegin_so.o", "crtend_so.o", "libandroid.so"}:
            raise ValueError("Unexpected historical NDK runtime lock")
        for name, sha in lock["driver_runtime"].items():
            verified(core.confined(crt/name), sha)
    for name, sha in lock["ordinary_sources"].items():
        if Path(name).name != name or not name.endswith((".cpp", ".h", ".S")) or name == CAL_HEADER:
            raise ValueError("Unexpected source lock member")
        verified(core.confined(HERE / "sources" / name), sha)
    source = core.confined(HERE / "sources")
    assembly = source / ASSEMBLY
    links = link_files(core, lock, STOCK_LIBS, GSI_LIBS, fresh_links)
    for name, sha in lock["ordinary_catalog"].items():
        verified(core.confined(HERE / "catalog" / name), sha)
    approved = None
    if a.compile_independent:
        out = core.confined(ROOT / "out/camera_backend" / a.run_id)
    else:
        private = local_unlinked(a.private_output_root)
        if not private.is_dir() or (private.is_relative_to(ROOT) and not (
                fresh_links is not None and private.is_relative_to(ROOT / "out/camera"))):
            p.error("private root must be a local directory outside the Git project")
        owner_only(private)
        approved = local_unlinked(a.factory_header)
        pin_file = local_unlinked(a.factory_header_pin_file)
        if (approved.name != CAL_HEADER or not approved.is_relative_to(private)
            or not pin_file.is_relative_to(private) or pin_file.parent != approved.parent):
            p.error("approved header and checksum file must share a directory in the private root")
        cal_sha = pin_file.read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[0-9a-f]{64}", cal_sha):
            p.error("factory header checksum file must contain exactly one lowercase SHA-256")
        verified(approved, cal_sha)
        out = private / ("backend-"+a.run_id)
    out.mkdir(parents=True, exist_ok=False)
    stage = out / "stage" if approved is not None else core.confined(out / "stage")
    stage.mkdir()
    report = {"schema": 1, "mode": "independent_objects" if a.compile_independent else "full_backend",
              "full_backend_built": False, "device_operations": [], "deployment_eligible": False,
              "readback_used_as_input": False, "stock_link_libraries": len(links),
              "catalog_required_for_backend": False, "approved_factory_header_used": bool(approved),
              "source_lock_sha256": digest(HERE / "build2-ordinary-lock.json"),
              "target_B_reference_sha256": EXPECTED, "objects": {}, "commands": {}}
    try:
        archive = core.confined(ROOT / "toolchain/local/controller-aosp-headers-2df3781.tar.gz")
        report["ordinary_headers_staged"] = (stage_private_headers(archive,stage,core)
            if approved is not None else core.headers(archive,stage))
        # Existing stock libraries are link-only, not copied from device readback or a prior backend.
        for name, library in links.items():
            shutil.copyfile(library, stage / name)
        env = None
        if approved is not None:
            temp = stage/"temp"
            temp.mkdir()
            env = os.environ | {k:str(temp) for k in ("TMP","TEMP","TMPDIR")}
        common = ["--target=aarch64-linux-android32", "-std=c++20", "-O2",
                  "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++",
                  "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
                  "-ffile-prefix-map="+str(source)+"=/vrx-rom",
                  "-ffile-prefix-map="+str(stage)+"=/vrx-build",
                  *[v for path in core.PREFIXES for v in ("-isystem", str(stage/path))]]
        includes = ["-I", str(stage), "-I", str(source)]
        if approved is not None:
            includes += ["-I",str(approved.parent)]
            common += ["-ffile-prefix-map="+str(approved.parent)+"=/vrx-build"]
        def call(label, argv):
            result = subprocess.run(list(map(str,argv)), cwd=stage, capture_output=True,
                                    text=True, errors="replace", env=env, timeout=240)
            diagnostics = result.stderr.splitlines()
            # Never store preprocessor text or diagnostics that could echo a per-device header.
            report["commands"][label] = {"exit":result.returncode,
               "diagnostic_count":sum("error:" in d for d in diagnostics),
               "undefined_count":sum("undefined symbol:" in d for d in diagnostics)}
            if result.returncode:
                miss = re.search(r"fatal error: '([A-Za-z0-9_./+-]+)' file not found",result.stderr)
                if miss and miss.group(1) == CAL_HEADER:
                    report["first_blocker"] = "approved factory header is unreachable"
                else:
                    report["first_blocker"] = label + " failed"
                raise ValueError(report["first_blocker"])
        if a.compile_independent:
            for name in INDEPENDENT:
                obj = out / (name+".o")
                call(name, [clang,*common,*includes,"-fPIC","-c",source/(name+".cpp"),"-o",obj])
                report["objects"][obj.name] = fmt(obj,1)
        else:
            bridge = stage / "image_buffer_factory.o"
            call("ordinary_assembly", [clang,"--target=aarch64-linux-android32","-c",assembly,"-o",bridge])
            report["objects"][bridge.name] = fmt(bridge,1)
            tus=[source/(s+".cpp") for s in ORDER]
            tus.insert(3,bridge)
            binary=out/TARGET
            call("backend", [clang,*common,"-nostdlib++","-L.",*tus,
                "-l:libc++.so","-lhidlbase","-lutils","-lcutils","-lfmq","-llog",
                "-l:vendor.oculus.hardware.sensors@1.0.so",
                "-l:android.hardware.camera.provider@2.4.so","-l:android.hardware.camera.device@3.2.so",
                *includes,"-lcamera_metadata","-landroid","-lnativewindow",
                "-l:android.hardware.graphics.mapper@3.0.so","-lEGL","-lGLESv3",
                "-ldl","-shared","-fPIC","-Wl,--no-undefined",
                "-Wl,-soname,"+TARGET,"-o",binary])
            report["backend"]=fmt(binary,3)
            report["full_backend_built"]=True
            report["known_B_reference_exact"]=report["backend"]=={"bytes":601824,"sha256":EXPECTED}
    finally:
        with (out/"receipt.json").open("x",encoding="utf-8") as f:
            json.dump(report,f,indent=2)
        print(json.dumps(report),flush=True)
    if not a.compile_independent and not report["full_backend_built"]:
        raise ValueError("Camera backend was not built")

if __name__ == "__main__":
    main()
