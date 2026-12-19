"""Exercise recovered camera behavior on Windows, with synthetic transports only."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

STUBS = {
    # No handles, hardware access, Android libraries or real EventFlag operations.
    "android/sensor.h": """#pragma once
struct ASensorManager; struct ALooper; struct ASensorEventQueue;
struct ASensor; struct ASensorEvent;
inline constexpr int ASENSOR_TYPE_ACCELEROMETER_UNCALIBRATED = 35;
inline constexpr int ASENSOR_TYPE_GYROSCOPE_UNCALIBRATED = 16;
""",
    "android/log.h": """#pragma once
inline constexpr int ANDROID_LOG_ERROR=6, ANDROID_LOG_INFO=4, ANDROID_LOG_VERBOSE=2;
inline int __android_log_print(int,const char*,const char*, ...) { return 0; }
""",
    "hidl/HidlTransportSupport.h": """#pragma once
#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>
namespace android {
using status_t = int;
template<class T> using sp = std::shared_ptr<T>;
namespace hardware {
template<class T> struct Return {};
struct hidl_handle { void* fixture; uintptr_t pad; };
struct alignas(8) hidl_string { uint64_t pad[2]; };
template<class T> using hidl_vec = std::vector<T>;
struct hidl_death_recipient {};
}}
""",
    "android/hidl/base/1.0/IBase.h": """#pragma once
#include <hidl/HidlTransportSupport.h>
namespace android::hidl::base::V1_0 {
struct IBase {
    using interfaceChain_cb=std::function<void()>;
    using interfaceDescriptor_cb=std::function<void()>;
    using getHashChain_cb=std::function<void()>;
    using getDebugInfo_cb=std::function<void()>;
    virtual ~IBase()=default;
    virtual hardware::Return<void> interfaceChain(interfaceChain_cb)=0;
    virtual hardware::Return<void> debug(const hardware::hidl_handle&,const hardware::hidl_vec<hardware::hidl_string>&)=0;
    virtual hardware::Return<void> interfaceDescriptor(interfaceDescriptor_cb)=0;
    virtual hardware::Return<void> getHashChain(getHashChain_cb)=0;
    virtual hardware::Return<void> setHALInstrumentation()=0;
    virtual hardware::Return<bool> linkToDeath(const sp<hardware::hidl_death_recipient>&, uint64_t)=0;
    virtual hardware::Return<void> ping()=0;
    virtual hardware::Return<void> getDebugInfo(getDebugInfo_cb)=0;
    virtual hardware::Return<void> notifySyspropsChanged()=0;
    virtual hardware::Return<bool> unlinkToDeath(const sp<hardware::hidl_death_recipient>&)=0;
};
}
""",
    "hidl/MQDescriptor.h": """#pragma once
#include <cstddef>
#include <deque>
#include <memory>
namespace android::hardware {
inline constexpr unsigned kSynchronizedReadWrite=1;
template<class T,unsigned> struct MQDescriptor {
    struct Shared {
        explicit Shared(size_t limit): capacity(limit) {}
        size_t capacity;
        std::deque<T> entries;
    };
    std::shared_ptr<Shared> state;
};
}
""",
    "fmq/MessageQueue.h": """#pragma once
#include <hidl/MQDescriptor.h>
namespace android::hardware {
template<class T,unsigned k> struct MessageQueue {
    using Descriptor=MQDescriptor<T,k>;
    using Shared=typename Descriptor::Shared;
    MessageQueue(const Descriptor& d,bool): state(d.state) {}
    bool isValid() const { return bool(state); }
    size_t getQuantumCount() const { return state->capacity; }
    size_t availableToRead() const { return state->entries.size(); }
    bool write(const T* v,size_t n) {
        if (n!=1 || state->entries.size()>=state->capacity) return false;
        state->entries.push_back(*v);
        return true;
    }
    bool read(T* v,size_t n) {
        if (n!=1 || state->entries.empty()) return false;
        *v=state->entries.front();
        state->entries.pop_front();
        return true;
    }
    std::shared_ptr<Shared> state;
};
}
""",
    "fmq/EventFlag.h": """#pragma once
namespace android::hardware {
struct EventFlag {
    int init_result=0, wake_result=0, wait_result=0;
    unsigned write_calls=0, read_calls=0;
};
}
""",
    "host_posix_compat.h": """#pragma once
#include <cerrno>
#include <ctime>
// No actual clock capture: only deterministic transformations run on the host.
using clockid_t=int;
inline int clock_gettime(clockid_t,timespec*) noexcept { errno=ENOSYS; return -1; }
#ifndef ESTALE
#define ESTALE 116
#endif
#ifndef ESHUTDOWN
#define ESHUTDOWN 108
#endif
""",
}
EXPECTED = (
    "publication_wire_and_exact_release", "stop_resume_retains_and_applies_backpressure",
    "wrong_ack_never_releases_other_lease", "duplicate_and_malformed_acks_do_not_recycle",
    "notification_failure_preserves_committed_ownership", "forward_full_and_release_throw",
    "return_callback_runs_outside_mutex", "color_all_layout_pairs_and_padding",
    "invalid_second_eye_no_partial_write", "timestamp_alignment_rejects_wrong_epoch_or_future",
    "mono_slot_and_pair_contract",
)
SOURCE_NAMES = (
    "vrx_meta_camera_queue.cpp", "vrx_meta_camera_queue.h", "vrx_meta_fmq_signal.h",
    "vrx_meta_imu.h", "vrx_meta_imu_packet.h", "vrx_android_imu.h",
    "vrx_sensor_time.h", "vrx_yuv420.h", "vrx_camera_slots.h",
)

def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

def plain(path: Path) -> None:
    """Reject reparse paths to keep fixture I/O confined to its named locations."""
    for piece in (path, *path.parents):
        if piece.is_symlink() or (piece.exists() and
                getattr(piece.lstat(), "st_file_attributes", 0) & 0x400):
            raise ValueError("Unexpected reparse point: " + str(piece))

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", args.run_id):
        parser.error("--run-id must be a short filename component")
    here = Path(__file__).absolute().parent
    repo = here.parents[1]
    core = repo / "src/system_ext/camera_core_recovery"
    output = repo / "out/camera_core_behavior" / args.run_id
    sdk = args.sdk_root.absolute()
    compiler = sdk / "msvc2022/VC/Tools/Llvm/x64/bin/clang++.exe"
    msvc = sdk / "msvc2022/VC/Tools/MSVC/14.44.35207"
    kit = sdk / "WindowsKits/10"
    linker = msvc / "bin/Hostx64/x64/link.exe"
    sources = [here / "fixture.cpp", core / "vrx_meta_camera_queue.cpp"]
    for path in (output, core, compiler, linker, *sources):
        plain(path)
    rows = json.loads((core / "source-lock.json").read_text(encoding="utf-8"))["files"]
    source_hashes = {row["path"]: row["sha256"] for row in rows if row["path"] in SOURCE_NAMES}
    for name in SOURCE_NAMES:
        path = core / name
        plain(path)
        if digest(path) != source_hashes.get(name):
            raise ValueError("Recovered source digest mismatch: " + name)
    output.mkdir(parents=True, exist_ok=False)
    stubs = output / "fixture_only_stubs"
    for relative, body in STUBS.items():
        stub = stubs / relative
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text(body, encoding="utf-8")
    env = os.environ.copy()
    for name in ("INCLUDE", "LIB", "LIBPATH", "CL", "_CL_", "LINK", "_LINK_", "CPATH",
                 "CPLUS_INCLUDE_PATH", "C_INCLUDE_PATH", "LIBRARY_PATH", "CCC_OVERRIDE_OPTIONS"):
        env.pop(name, None)
    env.update(TMP=str(output), TEMP=str(output))
    receipt = {"status": "incomplete", "target": "Windows x64 test-only executable",
               "fmq_eventflag_transport": "in-memory synthetic", "device_access": False,
               "firmware_input": False, "calibration_input": False, "firmware_built": False,
               "aarch64_runtime_validated": False, "production_equivalence": False,
               "recovered_source_sha256": source_hashes, "fixture_sha256": digest(sources[0]),
               "compiler_sha256": digest(compiler), "linker_sha256": digest(linker), "commands": []}

    def run(command: list[str], timeout: int=120) -> subprocess.CompletedProcess:
        proc = subprocess.run(command, cwd=output, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        receipt["commands"].append({"argv":command, "exit":proc.returncode,
                                   "stdout":proc.stdout,"stderr":proc.stderr})
        if proc.returncode:
            raise RuntimeError(proc.stderr.strip() or f"Command exited {proc.returncode}")
        return proc

    try:
        if "clang version 19.1.5" not in run([str(compiler), "--no-default-config", "--version"]).stdout:
            raise ValueError("Unexpected host compiler version")
        includes = [msvc / "include", *[kit / "Include/10.0.22621.0" / p for p in ("ucrt","shared","um")]]
        args_cc = [str(compiler), "--no-default-config", "--target=x86_64-pc-windows-msvc",
                   "-fms-compatibility-version=19.44", "-std=c++20", "-Wall", "-Wextra", "-Werror",
                   "-O2", "-D_CRT_USE_BUILTIN_OFFSETOF", "-nostdinc++",
                   "-I", str(core), "-I", str(stubs), "-include", str(stubs/"host_posix_compat.h"),
                   *[word for path in includes for word in ("-isystem", str(path))]]
        objects = []
        for source in sources:
            obj = output / (source.stem + ".obj")
            run([*args_cc, "-c", str(source), "-o", str(obj)])
            objects.append(str(obj))
        exe = output / "test_camera_core_behavior.exe"
        libs = [msvc / "lib/x64", kit / "Lib/10.0.22621.0/ucrt/x64",kit / "Lib/10.0.22621.0/um/x64"]
        run([str(linker), "/NOLOGO", "/INCREMENTAL:NO", "/BREPRO", f"/OUT:{exe}",
             *[f"/LIBPATH:{p}" for p in libs], *objects,
             "libcpmt.lib", "libcmt.lib", "libvcruntime.lib", "libucrt.lib", "kernel32.lib"])
        result = run([str(exe)], timeout=20).stdout.splitlines()
        if result != [f"PASS {name}" for name in EXPECTED]:
            raise ValueError("Missing or unexpected behavioral case result")
        receipt["status"] = "synthetic_behavior_passed"
        receipt["tests"] = list(EXPECTED)
        receipt["test_exe_sha256"] = digest(exe)
        print("\n".join(result))
        print(f"{len(EXPECTED)} synthetic behavior tests passed; no hardware or full firmware claim.")
    finally:
        (output/"verification.json").write_text(json.dumps(receipt, indent=2)+"\n", encoding="utf-8")

if __name__ == "__main__":
    main()
