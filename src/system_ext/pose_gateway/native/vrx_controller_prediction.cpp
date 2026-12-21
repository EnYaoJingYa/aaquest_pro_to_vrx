#include <android/log.h>
#include <android/sharedmem.h>
#include <dlfcn.h>
#include <jni.h>
#include <sys/mman.h>
#include <sys/stat.h>

#include <array>
#include <cerrno>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <string>
#include <vector>
#include "vrx_controller_prediction_time.h"

namespace {
struct VSharedMemory {
    int32_t fd;
    int32_t bytes;
};

// VRX 1154 libprediction.so. The firmware producer's other output fields
// are preserved as storage and are not interpreted by this client.
struct alignas(8) LenovoPose {
    std::array<std::byte, 8> leading;
    std::array<float, 4> orientation;
    std::array<float, 3> position;
    std::array<float, 3> linear_velocity;
    std::array<float, 3> angular_velocity;
    std::array<std::byte, 24> extra;
    float quality;
};

static_assert(sizeof(VSharedMemory) == 8);
static_assert(sizeof(LenovoPose) == 88 && offsetof(LenovoPose, quality) == 84);
static_assert(offsetof(LenovoPose, orientation) == 8 && offsetof(LenovoPose, position) == 24);
static_assert(offsetof(LenovoPose, linear_velocity) == 36);
static_assert(offsetof(LenovoPose, angular_velocity) == 48);

using BindPrediction = int (*)(int32_t, std::vector<VSharedMemory>);
using ReadPrediction = int (*)(int32_t, uint64_t, LenovoPose*);

struct RingIdentity {
    dev_t device;
    ino_t inode;
    bool operator==(const RingIdentity&) const = default;
};

// S1154 poseSharedMemoryInit (0x1b50) ignores type and resets BOTH cursors.
// The two hands select their halves only in getPoseWithPrediction. Keep one
// binding for HandShankService's pair, even across radio reconnects.
std::mutex predictor_mutex;
ReadPrediction read_pose;
void* factory_library;
std::string factory_path;
jobject ring_owner;
std::array<RingIdentity, 2> bound_rings{};
// Read-only duplicate view of the predictor's IMU mapping. It lives with
// the binding, never with the Java descriptor or a particular controller.
class ImuView {
public:
    ImuView() = default;
    ImuView(const ImuView&) = delete;
    ImuView& operator=(const ImuView&) = delete;
    ~ImuView() { if (data) munmap(data, vrx::kS1154ImuBytes); }
    uint8_t* data = nullptr;
};
ImuView prediction_imu;

bool ValidType(int32_t type) {
    return type == 1 || type == 2;
}

int CheckRing(const VSharedMemory& memory, int32_t expected_bytes, RingIdentity& identity) {
    if (memory.fd < 0 || memory.bytes != expected_bytes) return -EINVAL;
    struct stat information{};
    if (fstat(memory.fd, &information) != 0) return -errno;
    const size_t shared_bytes = ASharedMemory_getSize(memory.fd);
    const auto backing_bytes = shared_bytes != 0 ? static_cast<uint64_t>(shared_bytes)
        : information.st_size > 0 ? static_cast<uint64_t>(information.st_size) : 0;
    if (backing_bytes < static_cast<uint64_t>(expected_bytes)) {
        __android_log_print(ANDROID_LOG_ERROR, "VrxControllerPrediction",
                            "Factory ring size: declared=%d shared=%zu file=%lld mode=%o",
                            memory.bytes, shared_bytes, static_cast<long long>(information.st_size),
                            static_cast<unsigned>(information.st_mode));
        return -EMSGSIZE;
    }
    void* mapping = mmap(nullptr, expected_bytes, PROT_READ, MAP_SHARED, memory.fd, 0);
    if (mapping == MAP_FAILED) return -errno;
    if (munmap(mapping, expected_bytes) != 0) return -errno;
    identity = {information.st_dev, information.st_ino};
    return 0;
}

int AttachPredictor(JNIEnv* env, jobject owner, const std::string& path, int32_t type,
                    const VSharedMemory& imu, const VSharedMemory& pose) {
    constexpr int32_t imu_bytes = vrx::kS1154ImuBytes;
    constexpr int32_t pose_bytes = 27208;
    std::array<RingIdentity, 2> identities{};
    int result = CheckRing(imu, imu_bytes, identities[0]);
    if (result != 0) return result;
    result = CheckRing(pose, pose_bytes, identities[1]);
    if (result != 0) return result;

    std::lock_guard lock(predictor_mutex);
    if (factory_library != nullptr) {
        if (path != factory_path) return -ESTALE;
        if (ring_owner && env->IsSameObject(owner, ring_owner) && identities == bound_rings)
            return 0;
    }
    const bool first_bind = factory_library == nullptr;
    if (first_bind) {
        factory_library = dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
        if (factory_library == nullptr) {
            const char* detail = dlerror();
            __android_log_print(ANDROID_LOG_ERROR, "VrxControllerPrediction",
                                "Factory predictor load failed: %s",
                                detail != nullptr ? detail : "unknown dynamic loader error");
            return -ENOENT;
        }
        factory_path = path;
        read_pose = reinterpret_cast<ReadPrediction>(
            dlsym(factory_library, "getPoseWithPrediction"));
    }
    const auto bind = reinterpret_cast<BindPrediction>(
        dlsym(factory_library, "poseSharedMemoryInit"));
    if (bind == nullptr || read_pose == nullptr) {
        if (first_bind) {
            dlclose(factory_library);
            factory_library = nullptr;
            factory_path.clear();
            read_pose = nullptr;
        }
        return -ENOSYS;
    }
    ImuView candidate;
    void* view = mmap(nullptr, imu_bytes, PROT_READ, MAP_SHARED, imu.fd, 0);
    if (view == MAP_FAILED) return -errno;
    candidate.data = static_cast<uint8_t*>(view);
    jobject next = env->NewGlobalRef(owner);
    if (!next) return -ENOMEM;
    if (ring_owner) {
        // ashmem device/inode alone may be identical after producer death.
        // Release the old local predictor, never the remote tracking service.
        auto release = reinterpret_cast<int (*)()>(dlsym(factory_library, "SCTRL_CLI_release"));
        if (!release) {
            env->DeleteGlobalRef(next);
            return -ENOSYS;
        }
        release();
        env->DeleteGlobalRef(ring_owner);
        ring_owner = nullptr;
    }
    result = bind(type, {imu, pose});
    if (result != 0) {
        env->DeleteGlobalRef(next);
        if (first_bind) {
            dlclose(factory_library);
            factory_library = nullptr;
            factory_path.clear();
            read_pose = nullptr;
        }
        return result < 0 ? result : -EIO;
    }
    ring_owner = next;
    bound_rings = identities;
    std::swap(prediction_imu.data, candidate.data);
    __android_log_print(ANDROID_LOG_INFO, "VrxControllerPrediction",
                        "Shared S1154 predictor ready first=%d type=%d", first_bind, type);
    return 0;
}
}  // namespace

extern "C" JNIEXPORT jint JNICALL Java_local_vrx_bridge_LenovoControllerPrediction_nativeBind(
    JNIEnv* env, jclass, jobject owner, jstring directory, jint type,
    jint imu_fd, jint imu_bytes, jint pose_fd, jint pose_bytes) {
    if (!owner || directory == nullptr || !ValidType(type)) return -EINVAL;
    const char* utf = env->GetStringUTFChars(directory, nullptr);
    if (utf == nullptr) return -ENOMEM;
    const std::string path(utf);
    env->ReleaseStringUTFChars(directory, utf);
    if (path.empty() || path.front() != '/') return -EINVAL;
    return AttachPredictor(env, owner, path + "/libprediction.so", type,
                           {imu_fd, imu_bytes}, {pose_fd, pose_bytes});
}

extern "C" JNIEXPORT jint JNICALL Java_local_vrx_bridge_LenovoControllerPrediction_nativeRead(
    JNIEnv* env, jclass, jint type, jlong target_ns, jfloatArray output) {
    constexpr jsize elements = 20;
    if (!ValidType(type) || target_ns <= 0 || output == nullptr
        || env->GetArrayLength(output) != elements) return -EINVAL;
    LenovoPose pose{};
    {
        std::lock_guard lock(predictor_mutex);
        if (!ring_owner || read_pose == nullptr) return -ENODEV;
        const auto request_ns = vrx::PredictorRequestNs(prediction_imu.data, target_ns);
        if (!request_ns) return -ERANGE;
        const int result = read_pose(type, request_ns, &pose);
        if (result != 0) return result < 0 ? result : -EIO;
        // A mode transition makes the predictor's query time ambiguous.
        if (vrx::PredictorRequestNs(prediction_imu.data, target_ns) != request_ns) return -EAGAIN;
        if (target_ns / 1'000'000 % 100 < 10 &&
                __android_log_is_loggable(ANDROID_LOG_DEBUG, "VrxCompat", ANDROID_LOG_INFO)) {
            __android_log_print(ANDROID_LOG_DEBUG, "VrxCompat",
                                "VrxCompat request hand=%d target=%lld query=%llu",
                                2-type, (long long)target_ns, (unsigned long long)request_ns);
        }
    }
    // The firmware wrapper can return zero with a zeroed tracking quality
    // when its internal predictor did not produce a sample.
    if (pose.quality <= 0) return -EAGAIN;
    const auto& q = pose.orientation;
    const auto& p = pose.position;
    const auto& v = pose.linear_velocity;
    const auto& w = pose.angular_velocity;
    std::array<float, 3> linear_acceleration{}, angular_acceleration{};
    std::memcpy(linear_acceleration.data(), pose.extra.data(), 12);
    std::memcpy(angular_acceleration.data(), pose.extra.data() + 12, 12);
    const jfloat values[elements] = {
        q[0], q[1], q[2], q[3], p[0], p[1], p[2], v[0], v[1], v[2], w[0], w[1], w[2],
        linear_acceleration[0], linear_acceleration[1], linear_acceleration[2],
        angular_acceleration[0], angular_acceleration[1], angular_acceleration[2], pose.quality,
    };
    for (const float value : values) {
        if (!std::isfinite(value)) return -EPROTO;
    }
    if (q[0] == 0 && q[1] == 0 && q[2] == 0 && q[3] == 0) return -EPROTO;
    env->SetFloatArrayRegion(output, 0, elements, values);
    return env->ExceptionCheck() ? -EIO : 0;
}
