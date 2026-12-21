#include "vrx_controller_pose_bridge.h"
#include <android/sharedmem.h>
#include <bit>
#include <jni.h>
#include <sys/mman.h>
#include <sys/stat.h>

// Seven clock/status fields and three diagnostic coordinates. Keep the
// correlation ABI at seven fields and never advance the cursor for logging.
static constexpr jsize kEvidenceFields = 10;

extern "C" JNIEXPORT jint JNICALL Java_local_vrx_bridge_LenovoControllerPoseBridge_evidence(
        JNIEnv* env, jclass, jint fd, jint length, jint hand, jlongArray output) {
    if (!output || env->GetArrayLength(output) != kEvidenceFields || fd < 0 ||
            length != vrx::controller_pose_bytes || hand < 0 || hand > 1) return -EINVAL;
    struct stat info{};
    if (fstat(fd, &info)) return -errno;
    const auto shared = ASharedMemory_getSize(fd);
    if (shared ? shared < static_cast<size_t>(length) : info.st_size < length) return -EMSGSIZE;
    void* mapping = mmap(nullptr, length, PROT_READ, MAP_SHARED, fd, 0);
    if (mapping == MAP_FAILED) return -errno;
    vrx::PoseEvidence sample{};
    const int result = vrx::ReadPoseEvidence(mapping, length, hand, sample);
    if (munmap(mapping, length) != 0) return -errno;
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
    const jlong values[kEvidenceFields] = {
        sample.capture_ns, std::bit_cast<uint32_t>(sample.status),
        std::bit_cast<uint32_t>(sample.quality), sample.cursor,
        static_cast<jlong>(offset.lower_ns), static_cast<jlong>(offset.upper_ns),
        static_cast<jlong>(after), std::bit_cast<uint32_t>(sample.x),
        std::bit_cast<uint32_t>(sample.y), std::bit_cast<uint32_t>(sample.z)};
    env->SetLongArrayRegion(output, 0, kEvidenceFields, values);
    if (env->ExceptionCheck()) return -EIO;
    return result;
}

extern "C" JNIEXPORT jlong JNICALL Java_local_vrx_bridge_LenovoControllerPoseBridge_correlate(
        JNIEnv* env, jclass, jlongArray first, jlongArray last, jlong max_age_ns) {
    if (!first || !last || env->GetArrayLength(first) != kEvidenceFields ||
            env->GetArrayLength(last) != kEvidenceFields) return -EINVAL;
    jlong a[7], b[7];
    env->GetLongArrayRegion(first, 0, 7, a);
    if (env->ExceptionCheck()) return -EIO;
    env->GetLongArrayRegion(last, 0, 7, b);
    if (env->ExceptionCheck()) return -EIO;
    return vrx::CorrelatePoseClock(a, b, max_age_ns);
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
