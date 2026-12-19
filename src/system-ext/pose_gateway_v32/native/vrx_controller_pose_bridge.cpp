#include "vrx_controller_pose_bridge.h"
#include <android/sharedmem.h>
#include <bit>
#include <jni.h>
#include <sys/mman.h>
#include <sys/stat.h>

namespace {

struct RawPoseDiagnostic {
    int64_t capture_ns = 0;
    float status = 0;
    float quality = 0;
    int32_t cursor = -1;
};

int ReadRawPoseDiagnostic(
        const void* memory, size_t bytes, unsigned hand,
        RawPoseDiagnostic& output) {
    output = {};
    if (!memory || bytes != vrx::controller_pose_bytes || hand > 1 ||
            reinterpret_cast<uintptr_t>(memory) % alignof(int32_t)) {
        return -EINVAL;
    }
    const unsigned ring = 1 - hand;
    const auto* index = static_cast<const int32_t*>(memory) + ring;
    const int cursor = __atomic_load_n(index, __ATOMIC_ACQUIRE);
    output.cursor = cursor;
    if (cursor == -1) return -ENOTCONN;
    if (cursor < 0 || cursor >= 100) return -EPROTO;
    struct Entry {
        double seconds;
        float payload[32];
    } entry;
    const auto* p =
            static_cast<const uint8_t*>(memory) +
            8 + (100 * ring + cursor) * sizeof(Entry);
    std::memcpy(&entry, p, sizeof(entry));
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (cursor != __atomic_load_n(index, __ATOMIC_ACQUIRE)) return -EAGAIN;
    if (!(entry.seconds > 0 && entry.seconds < 9e9) ||
            !std::isfinite(entry.payload[23]) ||
            !std::isfinite(entry.payload[24])) {
        return -EBADMSG;
    }
    output.capture_ns = static_cast<int64_t>(entry.seconds * 1e9);
    output.status = entry.payload[23];
    output.quality = entry.payload[24];
    return 0;
}

}  // namespace

extern "C" JNIEXPORT jint JNICALL Java_local_vrx_bridge_LenovoControllerPoseBridge_evidence(
        JNIEnv* env, jclass, jint fd, jint length, jint hand, jlongArray output) {
    if (!output || env->GetArrayLength(output) != 7 || fd < 0 ||
            length != vrx::controller_pose_bytes || hand < 0 || hand > 1) return -EINVAL;
    struct stat info{};
    if (fstat(fd, &info)) return -errno;
    const auto shared = ASharedMemory_getSize(fd);
    if (shared ? shared < static_cast<size_t>(length) : info.st_size < length) return -EMSGSIZE;
    void* mapping = mmap(nullptr, length, PROT_READ, MAP_SHARED, fd, 0);
    if (mapping == MAP_FAILED) return -errno;
    RawPoseDiagnostic diagnostic;
    const int diagnostic_result =
            ReadRawPoseDiagnostic(mapping, length, hand, diagnostic);
    vrx::PoseEvidence sample{};
    const int result = vrx::ReadPoseEvidence(mapping, length, hand, sample);
    if (munmap(mapping, length) != 0) return -errno;
    if (diagnostic_result && result) {
        const jlong diagnostic_values[] = {
            diagnostic.capture_ns,
            std::bit_cast<uint32_t>(diagnostic.status),
            std::bit_cast<uint32_t>(diagnostic.quality),
            diagnostic.cursor,
            0,
            0,
            0,
        };
        env->SetLongArrayRegion(output, 0, 7, diagnostic_values);
        return result;
    }
    vrx::SensorClockOffset offset{};
    uint64_t before = 0, boot = 0, after = 0;
    if (!result) {
        for (unsigned attempt = 0; attempt < 3; ++attempt) {
            int rc = vrx::ReadSensorClockNs(CLOCK_MONOTONIC, before);
            if (!rc) rc = vrx::ReadSensorClockNs(CLOCK_BOOTTIME, boot);
            if (!rc) rc = vrx::ReadSensorClockNs(CLOCK_MONOTONIC, after);
            if (rc) return rc;
            rc = vrx::GetSensorClockOffset(before, boot, after, offset);
            if (!rc) break;
            if (rc != -EAGAIN || attempt == 2) return rc;
        }
    } else {
        (void)vrx::ReadSensorClockNs(CLOCK_MONOTONIC, after);
    }
    const int64_t capture =
            result ? diagnostic.capture_ns : sample.capture_ns;
    const float status = result ? diagnostic.status : sample.status;
    const float quality = result ? diagnostic.quality : sample.quality;
    const int32_t cursor = result ? diagnostic.cursor : sample.cursor;
    const jlong values[] = {capture, std::bit_cast<uint32_t>(status),
                            std::bit_cast<uint32_t>(quality), cursor,
                            static_cast<jlong>(offset.lower_ns), static_cast<jlong>(offset.upper_ns),
                            static_cast<jlong>(after)};
    env->SetLongArrayRegion(output, 0, 7, values);
    if (env->ExceptionCheck()) return -EIO;
    return result;
}

extern "C" JNIEXPORT jlong JNICALL Java_local_vrx_bridge_LenovoControllerPoseBridge_correlate(
        JNIEnv* env, jclass, jlongArray first, jlongArray last, jlong max_age_ns) {
    if (!first || !last || env->GetArrayLength(first) != 7 ||
            env->GetArrayLength(last) != 7) return -EINVAL;
    jlong a[7], b[7];
    env->GetLongArrayRegion(first, 0, 7, a);
    if (env->ExceptionCheck()) return -EIO;
    env->GetLongArrayRegion(last, 0, 7, b);
    if (env->ExceptionCheck()) return -EIO;
    return vrx::CorrelatePoseClock(a, b, max_age_ns);
}

extern "C" JNIEXPORT jlong JNICALL Java_local_vrx_bridge_LenovoControllerPoseBridge_correlateWindow(
        JNIEnv* env, jclass, jlongArray first, jlongArray last,
        jlong max_age_ns, jlong max_advance_ns) {
    if (!first || !last || env->GetArrayLength(first) != 7 ||
            env->GetArrayLength(last) != 7) return -EINVAL;
    jlong a[7], b[7];
    env->GetLongArrayRegion(first, 0, 7, a);
    if (env->ExceptionCheck()) return -EIO;
    env->GetLongArrayRegion(last, 0, 7, b);
    if (env->ExceptionCheck()) return -EIO;
    return vrx::CorrelatePoseClockWindow(
            a, b, max_age_ns, max_advance_ns);
}

extern "C" JNIEXPORT jint JNICALL Java_local_vrx_bridge_LenovoControllerPoseBridge_resolve(
        JNIEnv* env, jclass, jfloatArray poses, jlongArray metadata, jfloat quality,
        jfloatArray output) {
    if (!poses || !metadata || !output || env->GetArrayLength(poses) != 28 ||
            env->GetArrayLength(metadata) != 13 || env->GetArrayLength(output) != 14) return -EINVAL;
    float input[28], result[14];
    jlong meta[13];
    env->GetFloatArrayRegion(poses, 0, 28, input);
    if (env->ExceptionCheck()) return -EIO;
    env->GetLongArrayRegion(metadata, 0, 13, meta);
    if (env->ExceptionCheck()) return -EIO;
    const int code = vrx::ResolveControllerPose(input, meta, quality, result);
    if (code) return code;
    env->SetFloatArrayRegion(output, 0, 14, result);
    return env->ExceptionCheck() ? -EIO : 0;
}
