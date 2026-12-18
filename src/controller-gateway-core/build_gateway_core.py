"""Link a bounded Android controller core without ROM, device, or private input."""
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
ALLOW_NEEDED = frozenset(('libc.so','libdl.so','libm.so'))
EXPORTS = frozenset('gateway_core_'+name for name in ('align','predict','battery','profile_hand',
                                                     'haptic_decode','apply','clock'))


def sha(path: Path) -> str:
    """Hash a known source or tool input."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def plain(path: Path) -> None:
    """Reject Windows reparse paths and links in input and output ancestry."""
    for current in (path,*path.parents):
        if current.exists() and (current.is_symlink() or getattr(current.lstat(),'st_file_attributes',0)&0x400):
            raise ValueError(f'Reparse path forbidden: {current}')


def main() -> int:
    """Compile, link and audit the bounded shared library; do not load it."""
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-name',required=True)
    args=parser.parse_args()
    if not re.fullmatch(r'[a-z0-9-]{1,40}',args.run_name):
        parser.error('invalid run name')
    out=REPO/'out/controller-gateway-core'/args.run_name
    deps=HERE.parent
    inputs={
        **{name:HERE/name for name in ('gateway_core.h','gateway_core.cpp','vrx_controller_head_alignment.h',
                                      'vrx_controller_haptic.h','vrx_controller_battery_reply.h',
                                      'vrx_controller_selection.h')},
        **{'../controller-input-functional/'+name:deps/'controller-input-functional'/name for name in
           ('vrx_controller_gateway_buttons.h','vrx_controller_buttons.h','vrx_controller_imu.h','vrx_controller_ring.h')},
        '../controller-pose-core/vrx_controller_pose_input.h':deps/'controller-pose-core/vrx_controller_pose_input.h',
        '../odm/controller-session/vrx_qvr_head.h':deps/'odm/controller-session/vrx_qvr_head.h',
        '../odm/controller-session/vrx_qvr_head.cpp':deps/'odm/controller-session/vrx_qvr_head.cpp',
    }
    plain(out)
    lock=json.loads((HERE/'source-lock.json').read_text(encoding='utf-8-sig'))
    if lock.keys()!=inputs.keys():
        raise ValueError('Unexpected source lock fields')
    for key,path in inputs.items():
        plain(path)
        if sha(path)!=lock[key]:
            raise ValueError(f'Source mismatch: {key}')
    llvm=REPO/'toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64/bin'
    overlay=REPO/'toolchain/local/odm-controller-session-r27d'
    for name,digest in {
        'clang++.exe':'b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab',
        'ld.lld.exe':'f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51',
        'llvm-readelf.exe':'cf388203d30c2b5aa5cb3b274d128ed76c54aeb6f075ab3c3431897abcaf8da3',
    }.items():
        path=llvm/name
        plain(path)
        if sha(path)!=digest:
            raise ValueError(f'Tool mismatch: {name}')
    ndk_lock=json.loads((deps/'odm/controller-session/ndk-overlay.lock.json').read_text(encoding='utf-8'))
    for name,digest in ndk_lock['files'].items():
        path=overlay/name
        plain(path)
        if not path.resolve().is_relative_to(overlay.resolve()) or sha(path)!=digest:
            raise ValueError('NDK overlay path/hash mismatch')
    shared_crt=REPO/'toolchain/local/controller-gateway-r27d'
    for name,digest in {
        'crtbegin_so.o':'bebf9819c33047a4f32430adb255f278a6dec07269b0a0dd750339fa4dea40d6',
        'crtend_so.o':'60ac71634f21a7b2ba70e0c60deaaeee2058f4aa06b7000dc63677771a87c3b6',
        'libc++.a':'b57fd21d04be2aee1ef23d5a916acfd60f51236fb5c14de430e72e39900444eb',
    }.items():
        path=shared_crt/name
        plain(path)
        if sha(path)!=digest:
            raise ValueError(f'NDK shared-object CRT/linker script mismatch: {name}')
    out.mkdir(parents=True,exist_ok=False)
    env=os.environ.copy()
    for name in ('CPATH','CPLUS_INCLUDE_PATH','C_INCLUDE_PATH','LIBRARY_PATH','CCC_OVERRIDE_OPTIONS'):
        env.pop(name,None)
    env.update(TMP=str(out),TEMP=str(out))
    commands=[]

    def execute(exe: str, *argv: str) -> str:
        result=subprocess.run([str(llvm/exe),*argv],cwd=out,env=env,text=True,
                              capture_output=True,timeout=120)
        commands.append({'tool':exe,'exit':result.returncode,'stdout':result.stdout,'stderr':result.stderr})
        if result.returncode:
            (out/'failure.json').write_text(json.dumps(commands,indent=2),encoding='utf-8')
            raise RuntimeError(f'{exe} failed: {result.stderr}')
        return result.stdout

    flags=['--no-default-config','--target=aarch64-linux-android32','-std=c++20','-O2','-Wall','-Wextra',
           '-Werror','-nostdinc++','-isystem',str(overlay/'sysroot/usr/include/c++/v1'),
           '-fPIC','-fvisibility=hidden', '-fno-exceptions','-fno-rtti']
    for name in ('controller-input-functional','controller-pose-core','odm/controller-session'):
        flags.extend(('-I',str(deps/name)))
    objects=[]
    for source in (HERE/'gateway_core.cpp',inputs['../odm/controller-session/vrx_qvr_head.cpp']):
        obj=out/(source.stem+'.o')
        execute('clang++.exe',*flags,'-c',str(source),'-o',str(obj))
        header=execute('llvm-readelf.exe','-h',str(obj))
        if not all(token in header for token in ('ELF64','AArch64','REL (Relocatable file)')):
            raise ValueError('Invalid Android object')
        objects.append(obj)
    output=out/'libvrx_controller_core_offline.so'
    library=overlay/'sysroot/usr/lib/aarch64-linux-android'
    execute('clang++.exe','--no-default-config','--target=aarch64-linux-android32','-shared',
            '-nostartfiles','-static-libstdc++',f'-L{shared_crt}',f'-L{library}',
            '-Wl,--no-undefined,--exclude-libs,ALL,-z,relro,-z,now,-z,noexecstack',
            '-Wl,-soname,libvrx_controller_core_offline.so',str(shared_crt/'crtbegin_so.o'),
            *(str(obj) for obj in objects),str(shared_crt/'crtend_so.o'),'-o',str(output))
    inspect=execute('llvm-readelf.exe','--wide','-h','-l','-d','--dyn-syms',str(output))
    symbols={match.group(1) for match in re.finditer(
        r'(?:GLOBAL|WEAK|UNIQUE)\s+(?:DEFAULT|PROTECTED)\s+(?:\d+|ABS)\s+(\S+)\s*$',inspect,re.M)}
    imports={match.group(1) for match in re.finditer(
        r'(?:GLOBAL|WEAK)\s+DEFAULT\s+UND\s+(\S+)\s*$',inspect,re.M)}
    allowed_imports={'__cxa_finalize@LIBC','__cxa_atexit@LIBC','__register_atfork@LIBC',
                     'hypot@LIBC','atan2@LIBC','sincos@LIBC'}
    needed=set(re.findall(r'Shared library: \[([^]]+)\]',inspect))
    stack=next((part for part in inspect.splitlines() if 'GNU_STACK' in part),'')
    if (not all(value in inspect for value in ('ELF64','AArch64','DYN (Shared object file)','GNU_RELRO','BIND_NOW'))
            or ' RW ' not in stack or 'RWE' in stack or symbols!=EXPORTS or 'libc.so' not in needed
            or not needed<=ALLOW_NEEDED or imports!=allowed_imports):
        (out/'failure.json').write_text(json.dumps(commands,indent=2),encoding='utf-8')
        raise ValueError(f'Unexpected ELF header/exports/linkage: exports={symbols}, dependencies={needed}')
    receipt={'status':'android_link_and_elf_audit_passed','bytes':output.stat().st_size,'sha256':sha(output),
             'objects':{obj.name:sha(obj) for obj in objects},'exports':sorted(symbols),'imports':sorted(imports),'needed':sorted(needed),
             'uses_device':False,'uses_firmware':False,'uses_readback':False,'uses_calibration':False,
             'is_deployed_gateway':False,'is_full_rom':False,'commands':commands}
    (out/'verification.json').write_text(json.dumps(receipt,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in receipt.items() if k!='commands'},indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
