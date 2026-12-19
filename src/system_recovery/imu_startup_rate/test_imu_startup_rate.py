"""Check the exact archived pure IMU startup-rate header on synthetic events."""
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import sys

def main() -> None:
    """Pin the source and tools, build twice, and execute the same pure math offline."""
    recipe=Path(__file__).resolve().parent
    repo=recipe.parents[2]
    h=recipe/"vrx_imu_startup_rate.h"
    pin="8a2171d6736d8c4480edc3f3e690566c17498e60bfc05c2a079290d1d184e91e"
    helper=repo/"src/system_recovery/imu_packet/build_imu_packet.py"
    assert helper.is_file() and sha256(helper.read_bytes().replace(b"\r\n",b"\n")).hexdigest()=="ec68a9e72c71eb96cbf23888737550c80953f385f95f70104e4b6f79022625d4"
    spec=importlib.util.spec_from_file_location("checked_imu_compile_support",helper)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert h.is_file() and not h.is_symlink() and not getattr(h.lstat(),"st_file_attributes",0)&0x400
    assert sha256(h.read_bytes()).hexdigest()==pin
    tools,tool_count=module.check_toolchain()
    with tempfile.TemporaryDirectory(prefix="vrx-imu-startup-readiness-") as temp:
        stage=Path(temp).resolve(strict=True)
        include=stage/"include"
        hc=module.unpack_headers(include)
        source=stage/"startup_rate_fixture.cpp"
        source.write_bytes((recipe / "startup_rate_fixture.cpp").read_bytes().replace(b"\r\n",b"\n"))
        (stage/h.name).write_bytes(h.read_bytes())
        windows=Path(os.environ["SystemRoot"])
        env={"SystemRoot":str(windows),"TEMP":str(stage),"TMP":str(stage),"PATH":os.pathsep.join(str(t) for t in (tools,windows/"System32",windows))}
        def compile_once(n):
            cwd=stage/n;cwd.mkdir(); output=cwd/"startup_rate_fixture.elf"
            subprocess.run([str(tools/"clang++.exe"),"--target=aarch64-linux-android32","-std=c++20","-O2",
               "-Wall","-Wextra","-Werror","-fno-exceptions","-fno-rtti","-ffreestanding","-fno-builtin","-nostdinc++","-isystem",str(include),
               "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H","-nostdlib","-static","-Wl,--no-undefined",
               "-Wl,-e,VrxStartupRateFixture","-Wl,-Ttext=0x100000","-Wl,--build-id=none",str(source),"-o",str(output)],
               cwd=cwd,env=env,check=True,timeout=70)
            return output.read_bytes()
        elf=compile_once("clean-a")
        assert elf==compile_once("clean-b")
        entry,loads=module.parse_elf(elf)
        from unicorn import UC_ARCH_ARM64,UC_MODE_ARM,Uc
        from unicorn.arm64_const import UC_ARM64_REG_X0,UC_ARM64_REG_X1,UC_ARM64_REG_X2,UC_ARM64_REG_X3,UC_ARM64_REG_X4,UC_ARM64_REG_X30,UC_ARM64_REG_SP,UC_ARM64_REG_PC
        vm=Uc(UC_ARCH_ARM64,UC_MODE_ARM)
        vm.mem_map(0,module.MEM_LIMIT);vm.mem_map(0x900000,0x10000);vm.mem_map(0xA00000,0x1000)
        for addr,_,data in loads:
            if data:vm.mem_write(addr,data)
        sentinel=(0xA5A5A5A5A5A5A5A5,)*6
        def run(left,right,override=None):
            vm.mem_write(0x900000,struct.pack("<"+"Q"*len(left),*left))
            vm.mem_write(0x901000,struct.pack("<"+"Q"*len(right),*right))
            vm.mem_write(0x902000,struct.pack("<6Q",*sentinel))
            for reg,value in ((UC_ARM64_REG_X0,0x900000),(UC_ARM64_REG_X1,len(left) if override is None else override),
                              (UC_ARM64_REG_X2,0x901000),(UC_ARM64_REG_X3,len(right)),
                              (UC_ARM64_REG_X4,0x902000),(UC_ARM64_REG_X30,0xA00000),(UC_ARM64_REG_SP,0x90f000)):
                vm.reg_write(reg,value)
            vm.emu_start(entry,0xA00000,count=100000)
            assert vm.reg_read(UC_ARM64_REG_PC)==0xA00000
            status=struct.unpack("<i",struct.pack("<I",vm.reg_read(UC_ARM64_REG_X0)&0xffffffff))[0]
            return (status,*struct.unpack("<6Q",vm.mem_read(0x902000,48)))
        def series(period,count=24,start=10_000_000):
            return [start+i*period for i in range(count)]
        a=series(976563);slow=series(10_000_000,6);dup=a[:11]+a[10:11]+[a[9]]+a[11:]; fast=series(899999)
        situations=[
          ("no samples",[],[],(0,0,0,0,0,0,0)),
          ("single events insufficient",a[:1],a[:1],(0,0,0,0,0,a[0],a[0])),
          ("both native",a,a,(0,976563,976563,19,0,a[-1],a[-1])),
          ("23 samples insufficient",a[:23],a,(0,976563,976563,2,0,a[22],a[-1])),
          ("at skew limit",a,[t+2200000 for t in a],(0,976563,976563,19,0,a[-1],a[-1]+2200000)),
          ("one ns beyond skew",a,[t+2200001 for t in a],(0,976563,976563,3,0,a[-1],a[-1]+2200001)),
          ("duplicates and backwards time",dup,a,(0,976563,976563,19,2,a[-1],a[-1])),
          ("slow ready threshold",slow,slow,(0,10000000,10000000,12,0,slow[-1],slow[-1])),
          ("five slow events insufficient",slow[:5],slow,(0,10000000,10000000,8,0,slow[4],slow[-1])),
          ("slightly too fast",fast,fast,(0,899999,899999,0,0,fast[-1],fast[-1])),
          ("lower native bound",series(900000),series(900000),(0,900000,900000,19,0,30700000,30700000)),
          ("upper native bound",series(1100000),series(1100000),(0,1100000,1100000,19,0,35300000,35300000)),
          ("too late per sample",series(1100001),series(1100001),(0,1100001,1100001,0,0,35300023,35300023)),
          ("most recent 24 after burst",a[:8]+series(1000000,start=100000000),series(1000000,start=100000000),(0,1000000,1000000,19,0,123000000,123000000)),
        ]
        for name,left,right,expected in situations:
            got=run(left,right)
            assert got==expected,(name,got,expected)
        assert run(a,a,65)==(-22,*sentinel)
        print(json.dumps({"status":"pure_startup_rate_rebuilt_and_synthetic_checks_passed","abi":"AArch64 ELF64","bytes":len(elf),"sha256":sha256(elf).hexdigest(),
         "independent_builds":2,"identical":True,"checks":len(situations)+1,"sdk_files_checked":tool_count,
         "source_path":"vrx_imu_startup_rate.h","source_sha256":pin,"runtime_built":False,"readback_used_as_build_input":False,"hardware_access":False},indent=2))


if __name__ == "__main__":
    main()
