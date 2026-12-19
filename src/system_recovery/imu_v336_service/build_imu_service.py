"""Build only the pinned V336 IMU service and its fresh shared-library dependency."""
from __future__ import annotations

import argparse
import hashlib
import json
import runpy
import struct
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve(strict=True).parents[3]
CANONICAL = PROJECT / 'src/system_recovery/imu_v336/build_imu_library.py'
SOURCE_PATH = Path(__file__).resolve(strict=True).with_name('vrx_meta_imu_service.cpp')
SOURCE_SHA = '1f5a66cf20ab38145e38d2b3995b5e272ce03467d111228b92a041ced6cfe621'
LIB_SHA = '5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff'
TARGET_SHA = '1090b1a2a66a2dc4d01942fa7d077137898457e08b753e6da53f2102ea737314'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk-root', required=True, type=Path)
    parser.add_argument('--run-id', required=True)
    args = parser.parse_args(argv)
    if not args.run_id.startswith('service-'):
        parser.error('--run-id must start with service- and be unused')
    SDK = args.sdk_root.resolve()
    RUN_ID = args.run_id
    phase='checked_ordinary_source'
    try:
     m=runpy.run_path(str(CANONICAL),run_name='imu_v336_link_dependency')
     require=m['require']
     require(m['PROJECT']==PROJECT,'Pinned project root mismatch')
     require(m['TARGET_SHA']==LIB_SHA,'Pinned dependency target mismatch')
     m['regular_file'](SOURCE_PATH)
     require(SOURCE_PATH.stat().st_size==4085,'Service source size mismatch')
     service_source=SOURCE_PATH.read_bytes()
     require(hashlib.sha256(service_source).hexdigest()==SOURCE_SHA,'Service source SHA mismatch')
     dest=m['run_path'](RUN_ID)
     require(not dest.exists() and not dest.is_symlink(),'New isolated run required')
     phase='verify_pinned_stock_inputs'
     native,interfaces=m['read_pinned_inputs']()
     for path,digest in m['TOOL_PINS'].items():
      m['verify_file'](SDK/path,digest)
     m['verify_file'](m['AOSP_ARCHIVE'],m['AOSP_SHA'])
     m['verify_file'](m['VNDK_APEX'],m['VNDK_SHA'])
     libraries,ledger=m['read_stock_libraries']()
     require(set(['vendor.oculus.hardware.sensors@1.0.so','libhidlbase.so','libutils.so','libc++.so','liblog.so']) <= set(libraries),'Required service dependency missing')
     m['prepare_output'](dest)
     binary=dest/m['SONAME']
     service=dest/'vrx-meta-imu-service'
     with tempfile.TemporaryDirectory(prefix='service-stage-',dir=dest) as temp:
      work=Path(temp);m['safe_directory'](work);require(work.resolve(strict=True).parent==dest,'Temporary redirect')
      stage,src,temp_dir=(work/name for name in ('staging','src','tmp'))
      for f in (stage,src,temp_dir):f.mkdir()
      package=work/'aidl'/m['PACKAGE_PATH'];package.mkdir(parents=True)
      for files,folder in ((native,src),(interfaces,package),(libraries,stage)):
       for name,data in files.items():
        with (folder/name).open('xb') as writer:writer.write(data)
      source=src/'vrx_meta_imu_service.cpp'
      with source.open('xb') as writer:writer.write(service_source)
      phase='fresh_canonical_shared_library'
      m['stage_headers'](stage)
      generated_headers,generated=m['generate_aidl'](SDK,stage,package,temp_dir)
      m['run_tool'](m['shared_command'](SDK,stage,src,generated_headers,generated,binary),stage,temp_dir,'Fresh exact canonical IMU dependency')
      lib_size,lib_sha,known_match=m['verify_elf'](binary)
      require(known_match and lib_sha==LIB_SHA,'Fresh library dependency does not match')
      phase='isolated_service_link'
      prefix=[f'-ffile-prefix-map={form}={mapped}' for path,mapped in ((stage,'/vrx-build'),(src,'/vrx-rom')) for form in (str(path),path.as_posix())]
      includes=[arg for folder in m['AOSP_HEADER_DIRS'] for arg in ('-isystem',str(stage/folder))]
      argv=[SDK/m['NDK_BIN']/'clang++.exe','--target=aarch64-linux-android32','-std=c++20','-O2','-Wall','-Wextra','-Werror','-fno-rtti','-nostdinc++','-nostdlib++','-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H',*prefix,*includes,'-L.',f'-L{dest}',source,'-lvrx_meta_imu','-l:vendor.oculus.hardware.sensors@1.0.so','-lhidlbase','-lutils','-l:libc++.so','-llog','-Wl,--no-undefined','-o',service]
      m['run_tool'](argv,stage,temp_dir,'Independent AArch64 IMU service')
     phase='verify_service_target'
     m['regular_file'](service)
     b=service.read_bytes()
     require(len(b)>64 and b[:6]==b'\x7fELF\x02\x01','Not an ELF64 LE executable')
     et,arch=struct.unpack_from('<HH',b,16)
     entry=struct.unpack_from('<Q',b,24)[0]
     require(et in (2,3) and arch==183 and entry!=0,'Unexpected ELF type, machine or entry')
     digest=hashlib.sha256(b).hexdigest()
     result={'status':'service_matches_historical_target' if digest==TARGET_SHA else 'service_historical_target_mismatch','artifact':service.relative_to(PROJECT).as_posix(),'size':len(b),'sha256':digest,'expected_historical_sha256':TARGET_SHA,'source_sha256':SOURCE_SHA,'fresh_dependency_sha256':lib_sha,'fresh_dependency_exact':True,'direct_b_readback_tested':False,'device_access':False,'stock_only_dependencies':True,'historic_binary_used':False,'deployable':False}
     with (dest/'service-result.json').open('x',encoding='utf-8',newline='\n') as fp:
      json.dump(result,fp,indent=2,sort_keys=True);fp.write('\n')
     print(json.dumps(result,sort_keys=True))
     return 0 if digest==TARGET_SHA else 3
    except Exception as exc:
     print(json.dumps({'status':'service_build_stopped','phase':phase,'type':type(exc).__name__}))
     msg=str(exc)
     import re
     if re.search(r'\b(?:error:|undefined symbol:)\b',msg,re.I) and not re.search(r'calibr|persist\.img|private|serial|crypto|key|sign|avb|vbmeta',msg,re.I):
      print(json.dumps({'ordinary_compiler_error':msg[:320]}))
     return 1


if __name__ == '__main__':
    raise SystemExit(main())
