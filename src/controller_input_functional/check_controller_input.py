"""Run the recovered production controller core against synthetic Windows fixtures."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

HERE = Path(__file__).absolute().parent
REPO = HERE.parents[1]
CODEC = HERE.parent / 'controller_pose_core'


def sha(path: Path) -> str:
    """Identify a source or tool without using any device inputs."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def plain(path: Path) -> None:
    """Reject symlinks and Windows junctions along new output and input paths."""
    for parent in (path, *path.parents):
        if parent.exists() and (parent.is_symlink() or getattr(parent.lstat(), 'st_file_attributes', 0) & 0x400):
            raise ValueError(f'Reparse path forbidden: {parent}')


def run() -> int:
    """Compile the real core, run synthetic host tests, and cross-compile Android."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk-root', required=True, type=Path)
    parser.add_argument('--run-name', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[a-z0-9-]{1,40}', args.run_name):
        parser.error('invalid run name')
    out = REPO / 'out/controller_input_functional' / args.run_name
    for path in (HERE, CODEC, args.sdk_root.absolute(), out):
        plain(path)
    fixtures = {
        'test_controller_input.cpp': HERE / 'test_controller_input.cpp',
        '../controller_pose_core/vrx_controller_pose_input.h': CODEC / 'vrx_controller_pose_input.h',
        **{name: HERE / name for name in ('vrx_controller_gateway_buttons.h', 'vrx_controller_buttons.h',
                                        'vrx_controller_imu.h', 'vrx_controller_ring.h')},
    }
    lock = json.loads((HERE/'source-lock.json').read_text(encoding='utf-8-sig'))
    if lock.keys() != fixtures.keys():
        raise ValueError('Unexpected source lock fields')
    for name, path in fixtures.items():
        plain(path)
        if sha(path) != lock[name]:
            raise ValueError(f'Source mismatch: {name}')
    sdk = args.sdk_root.absolute()
    msvc = sdk/'msvc2022/VC/Tools/MSVC/14.44.35207'
    kit = sdk/'WindowsKits/10'
    compiler = sdk/'msvc2022/VC/Tools/Llvm/x64/bin/clang++.exe'
    linker = msvc/'bin/Hostx64/x64/link.exe'
    llvm = REPO/'toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64/bin'
    inputs = {
        compiler: '20a8e84f2bd6a9b771f05caf764a67054e917177d132d119986e7c7936e148b8',
        linker: 'a364af801a8539e4324d9489313dbf001d959128451fc99a27b24676bbac058f',
        llvm/'clang++.exe': 'b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab',
        llvm/'llvm-readelf.exe': 'cf388203d30c2b5aa5cb3b274d128ed76c54aeb6f075ab3c3431897abcaf8da3',
    }
    for path, digest in inputs.items():
        plain(path)
        if sha(path) != digest:
            raise ValueError(f'Tool mismatch: {path.name}')
    overlay = REPO/'toolchain/local/odm-controller-session-r27d'
    plain(overlay)
    platform_lock = json.loads((REPO/'src/odm/controller_session/ndk-overlay.lock.json').read_text(encoding='utf-8'))
    for name,digest in platform_lock['files'].items():
        path = overlay/name
        if not path.resolve().is_relative_to(overlay.resolve()):
            raise ValueError('NDK path outside overlay')
        plain(path)
        if sha(path) != digest:
            raise ValueError(f'NDK overlay mismatch: {name}')
    out.mkdir(parents=True,exist_ok=False)
    env = os.environ.copy()
    for key in ('INCLUDE','LIB','LIBPATH','CL','_CL_','LINK','_LINK_','CPATH','CPLUS_INCLUDE_PATH',
                'C_INCLUDE_PATH','LIBRARY_PATH','CCC_OVERRIDE_OPTIONS'):
        env.pop(key,None)
    env.update(TMP=str(out),TEMP=str(out))
    commands: list[dict[str, object]] = []

    def execute(*command: str) -> str:
        result = subprocess.run(command,cwd=out,env=env,text=True,capture_output=True,timeout=90)
        commands.append({'step':Path(command[0]).name,'exit':result.returncode,
                         'stdout':result.stdout,'stderr':result.stderr})
        if result.returncode:
            (out/'failure.json').write_text(json.dumps(commands,indent=2),encoding='utf-8')
            raise RuntimeError(f'Fixture command failed: {command[0]}: {result.stderr}')
        return result.stdout

    include = [msvc/'include', *(kit/'Include/10.0.22621.0'/sub for sub in ('ucrt','shared','um'))]
    include_flags = [part for folder in include for part in ('-isystem',str(folder))]
    host_obj = out/'test_controller_input.obj'
    source = HERE/'test_controller_input.cpp'
    execute(str(compiler),'--no-default-config','--target=x86_64-pc-windows-msvc',
            '-fms-compatibility-version=19.44','-std=c++20','-Wall','-Wextra','-Werror','-O2',
            '-D_CRT_USE_BUILTIN_OFFSETOF','-nostdinc++',*include_flags,'-I',str(CODEC),
            '-c',str(source),'-o',str(host_obj))
    test = out/'test_controller_input.exe'
    libraries = [msvc/'lib/x64',kit/'Lib/10.0.22621.0/ucrt/x64',kit/'Lib/10.0.22621.0/um/x64']
    execute(str(linker),'/NOLOGO','/INCREMENTAL:NO','/BREPRO',f'/OUT:{test}',
            *(f'/LIBPATH:{path}' for path in libraries),str(host_obj),
            'libcmt.lib','libvcruntime.lib','libucrt.lib','kernel32.lib')
    host_result = execute(str(test)).strip()
    if not re.fullmatch(r'PASS [0-9]+ synthetic production controller input checks', host_result):
        raise ValueError('Unexpected host fixture output')
    android_obj = out/'test_controller_input_android.o'
    execute(str(llvm/'clang++.exe'),'--target=aarch64-linux-android32','-std=c++20',
            '-Wall','-Wextra','-Werror','-O2','-nostdinc++','-isystem',str(overlay/'sysroot/usr/include/c++/v1'),
            '-I',str(CODEC),'-c',str(source),'-o',str(android_obj))
    header = execute(str(llvm/'llvm-readelf.exe'),'-h',str(android_obj))
    if not all(word in header for word in ('ELF64','AArch64','REL (Relocatable file)')):
        raise ValueError('Expected Android AArch64 relocatable fixture')
    receipt = {'host_result':host_result,'host_sha256':sha(test),
               'android_fixture_sha256':sha(android_obj),'android_fixture_bytes':android_obj.stat().st_size,
               'device_access':False,'hardware_test':False,'firmware_or_private_input':False,
               'sources':lock,'commands':commands}
    (out/'verification.json').write_text(json.dumps(receipt,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({key:value for key,value in receipt.items() if key!='commands'},indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(run())
