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

// The factory ABI has global mappings and VRX 1154 exports no DeInit. Each
// physical type (1=right, 2=left) may bind once in this process; a replacement
// ring for an already-bound hand requires a new process because reinitializing
// that type leaks the previous mapping.
std::mutex predictor_mutex;
ReadPrediction read_pose;
void* factory_library;
std::string factory_path;
struct BoundType {
    bool bound = false;
    std::array<RingIdentity, 2> rings{};
};
std::array<BoundType, 2> bound_types;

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

int AttachPredictor(const std::string& path, int32_t type,
                    const VSharedMemory& imu, const VSharedMemory& pose) {
    constexpr int32_t imu_bytes = 512008;
    constexpr int32_t pose_bytes = 27208;
    std::array<RingIdentity, 2> identities{};
    int result = CheckRing(imu, imu_bytes, identities[0]);
    if (result != 0) return result;
    result = CheckRing(pose, pose_bytes, identities[1]);
    if (result != 0) return result;

    std::lock_guard lock(predictor_mutex);
    if (factory_library != nullptr) {
        if (path != factory_path) return -ESTALE;
        BoundType& existing = bound_types[type - 1];
        if (existing.bound) return identities == existing.rings ? 0 : -ESTALE;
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
    result = bind(type, {imu, pose});
    if (result != 0) {
        if (first_bind) {
            dlclose(factory_library);
            factory_library = nullptr;
            factory_path.clear();
            read_pose = nullptr;
        }
        return result < 0 ? result : -EIO;
    }
    bound_types[type - 1].bound = true;
    bound_types[type - 1].rings = identities;
    return 0;
}
}  // namespace

extern "C" JNIEXPORT jint JNICALL Java_local_vrx_bridge_LenovoControllerPrediction_nativeBind(
    JNIEnv* env, jclass, jstring directory, jint type,
    jint imu_fd, jint imu_bytes, jint pose_fd, jint pose_bytes) {
    if (directory == nullptr || !ValidType(type)) return -EINVAL;
    const char* utf = env->GetStringUTFChars(directory, nullptr);
    if (utf == nullptr) return -ENOMEM;
    const std::string path(utf);
    env->ReleaseStringUTFChars(directory, utf);
    if (path.empty() || path.front() != '/') return -EINVAL;
    return AttachPredictor(path + "/libprediction.so", type,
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
        if (read_pose == nullptr) return -ENODEV;
        const int result = read_pose(type, static_cast<uint64_t>(target_ns), &pose);
        if (result != 0) return result < 0 ? result : -EIO;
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
