"""Build and test the isolated controller codec; never accesses firmware or devices."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def plain(path: Path) -> None:
    for parent in (path, *path.parents):
        if parent.exists() and (parent.is_symlink() or getattr(parent.lstat(), 'st_file_attributes', 0) & 0x400):
            raise ValueError(f'Reparse path forbidden: {parent}')


def run() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk-root', type=Path)
    parser.add_argument('--android-only', action='store_true')
    parser.add_argument('--run-name', required=True)
    args = parser.parse_args()
    if not args.android_only and args.sdk_root is None:
        parser.error('--sdk-root is required unless --android-only is used')
    if not re.fullmatch(r'[a-z0-9-]{1,40}', args.run_name):
        raise ValueError('Invalid run name')
    here = Path(__file__).absolute().parent
    repo = here.parents[1]
    output = repo / 'out/controller_pose_core' / args.run_name
    for path in (here, output, *([args.sdk_root] if args.sdk_root else [])):
        plain(path)
    source_lock = json.loads((here / 'source-lock.json').read_text(encoding='utf-8-sig'))
    for name, digest in source_lock.items():
        path = here / name
        if path.parent != here or sha(path) != digest:
            raise ValueError(f'Source mismatch: {name}')
    sdk = args.sdk_root if args.sdk_root else here
    msvc = sdk / 'msvc2022/VC/Tools/MSVC/14.44.35207'
    kit = sdk / 'WindowsKits/10'
    compiler = sdk / 'msvc2022/VC/Tools/Llvm/x64/bin/clang++.exe'
    linker = msvc / 'bin/Hostx64/x64/link.exe'
    llvm = repo / 'toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64'
    overlay = repo / 'toolchain/local/odm-controller-session-r27d'
    for tool, digest in {
        llvm / 'bin/clang++.exe': 'b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab',
        llvm / 'bin/llvm-readelf.exe': 'cf388203d30c2b5aa5cb3b274d128ed76c54aeb6f075ab3c3431897abcaf8da3',
    }.items():
        plain(tool)
        if sha(tool) != digest:
            raise ValueError('Android tool hash mismatch')
    lock = json.loads((repo / 'src/odm/controller_session/ndk-overlay.lock.json').read_text())
    for name, digest in lock['files'].items():
        candidate = overlay / name
        plain(candidate)
        if not candidate.resolve().is_relative_to(overlay.resolve()) or sha(candidate) != digest:
            raise ValueError('Android C++ overlay mismatch')
    for tool in (() if args.android_only else (compiler, linker)):
        plain(tool)
        if not tool.is_file():
            raise ValueError(f'Missing host tool: {tool}')
    output.mkdir(parents=True, exist_ok=False)
    env = os.environ.copy()
    for name in ('INCLUDE','LIB','LIBPATH','CL','_CL_','LINK','_LINK_','CPATH','CPLUS_INCLUDE_PATH','C_INCLUDE_PATH','LIBRARY_PATH','CCC_OVERRIDE_OPTIONS'):
        env.pop(name, None)
    env.update(TMP=str(output), TEMP=str(output))
    commands = []
    def execute(command: list[str]) -> subprocess.CompletedProcess:
        proc = subprocess.run(command, cwd=output, env=env, text=True, capture_output=True, timeout=120)
        commands.append({'argv':command, 'exit':proc.returncode, 'stdout':proc.stdout, 'stderr':proc.stderr})
        if proc.returncode:
            (output / 'failure.json').write_text(json.dumps(commands,indent=2),encoding='utf-8')
            raise RuntimeError(f'Command failed: {command[0]}: {proc.stderr}')
        return proc
    result = 'not_run_android_only'
    exe = None
    if not args.android_only:
        banner = execute([str(compiler), '--no-default-config', '--version']).stdout
        if 'clang version 19.1.5' not in banner:
            raise ValueError('Unexpected host compiler version')
        inc = [msvc / 'include'] + [kit / 'Include/10.0.22621.0' / p for p in ('ucrt','shared','um')]
        flags = [item for folder in inc for item in ('-isystem',str(folder))]
        obj = output / 'test_pose_codec.obj'
        execute([str(compiler),'--no-default-config','--target=x86_64-pc-windows-msvc','-fms-compatibility-version=19.44','-std=c++20','-Wall','-Wextra','-Werror','-O2','-UNDEBUG','-D_CRT_USE_BUILTIN_OFFSETOF','-nostdinc++',*flags,'-c',str(here/'test_pose_codec.cpp'),'-o',str(obj)])
        exe = output / 'test_pose_codec.exe'
        libs = [msvc / 'lib/x64', kit / 'Lib/10.0.22621.0/ucrt/x64', kit / 'Lib/10.0.22621.0/um/x64']
        execute([str(linker),'/NOLOGO','/INCREMENTAL:NO','/BREPRO',f'/OUT:{exe}',*[f'/LIBPATH:{p}' for p in libs],str(obj),'libcmt.lib','libvcruntime.lib','libucrt.lib','kernel32.lib'])
        result = execute([str(exe)]).stdout.strip()
    target = output / 'pose_codec_leaf.o'
    execute([str(llvm/'bin/clang++.exe'),'--target=aarch64-linux-android32','-std=c++20','-O2','-Wall','-Wextra','-Werror','-nostdinc++','-isystem',str(overlay/'sysroot/usr/include/c++/v1'),'-c',str(here/'pose_codec_leaf.cpp'),'-o',str(target)])
    header = execute([str(llvm/'bin/llvm-readelf.exe'),'-h',str(target)]).stdout
    if 'AArch64' not in header or 'ELF64' not in header or 'REL (Relocatable file)' not in header:
        raise ValueError('Unexpected Android object type')
    receipt = {'status':'android_object_built_host_not_run' if args.android_only else 'synthetic_tests_passed_android_object_built','host_result':result,'source':source_lock,'host_exe_sha256':sha(exe) if exe else None,'android_object_sha256':sha(target),'android_object_bytes':target.stat().st_size,'host_compiler_sha256':sha(compiler) if not args.android_only else None,'host_linker_sha256':sha(linker) if not args.android_only else None,'device_access':False,'private_calibration_input':False,'firmware_or_readback_input':False,'full_gateway_built':False,'firmware_built':False,'commands':commands}
    (output/'verification.json').write_text(json.dumps(receipt,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in receipt.items() if k!='commands'},indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(run())
