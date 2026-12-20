#include "vrx_controller_heads.h"

#include "vrx_controller_qvr_protocol.h"

#include <android/hidl/base/1.0/IBase.h>
#include <android/hidl/manager/1.0/IServiceManager.h>
#include <android/log.h>
#include <array>
#include "vrx_tracking_progress.h"
#include <android/binder_ibinder.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <unistd.h>
#include <atomic>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <dlfcn.h>
#include <hidl/HidlBinderSupport.h>
#include <hidl/ServiceManagement.h>
#include <hidl/Status.h>
#include <hwbinder/IBinder.h>
#include <hwbinder/Parcel.h>
#include <memory>
#include <mutex>
#include <sys/system_properties.h>
#include <time.h>

namespace vrx {
namespace {

constexpr char kTag[] = "VrxControllerHeads";
constexpr uint64_t kReconnectDelayNs = 100'000'000ULL;
constexpr uint64_t kQuestRetryDelayNs = 250'000'000ULL;

uint64_t TrackingGeneration() {
    const auto* property = __system_property_find("init.svc.trackingservice");
    uint64_t generation = 0;
    if (property) __system_property_read_callback(property,
        [](void* dst, const char*, const char* value, uint32_t serial) {
            if (std::strcmp(value, "running") == 0)
                *static_cast<uint64_t*>(dst) = (1ULL << 32) | serial;
        }, &generation);
    return generation;
}

// Low bit blocks registration. Higher bits distinguish a full freeze/thaw
// between two controller updates even if no hand was awake at the time.
std::atomic<uint64_t> head_epoch{0};

uint64_t NowNs();
uint64_t ReadIotFault() {
    char value[PROP_VALUE_MAX]{}, extra;
    unsigned long long since = 0, pulse = 0;
    if (__system_property_get("sys.vrx.iot_stall", value) <= 0 ||
        sscanf(value, "%llu:%llu%c", &since, &pulse, &extra) != 2) return 0;
    return IotFaultEpoch(since, pulse, NowNs() / 1'000'000ULL);
}

uint64_t MountEpoch() {
    uint64_t epoch = 0;
    const auto* p = __system_property_find("sys.hmt.mounted");
    if (p) __system_property_read_callback(p,
        [](void* dst, const char*, const char* value, uint32_t serial) {
            if (!std::strcmp(value, "1")) *static_cast<uint64_t*>(dst) = (1ULL << 32) | serial;
        }, &epoch);
    return epoch;
}

struct DumpReader {
    int fd;
    TrackingSample sample{};
};

void* DrainTracking(void* arg) {
    auto& reader = *static_cast<DumpReader*>(arg);
    FILE* stream = fdopen(reader.fd, "r");
    if (!stream) { close(reader.fd); return nullptr; }
    auto& s = reader.sample;
    bool seen = false, continuation = false;
    char row[1024];
    while (fgets(row, sizeof(row), stream)) {
        const bool skip = continuation;
        continuation = !strchr(row, '\n');
        if (continuation || skip) continue;
        const char* line = row + strspn(row, " \t.*");
        if (!seen && strstr(line, "Tracking Level:") && !strstr(line, "READ AS POSE") &&
            !strstr(line, "InHand:")) {
            seen = true;
            const bool timed = strstr(line, "Valid: Yes") &&
                sscanf(line, "Time: %lf", &s.head) == 1;
            s.valid = timed && strstr(line, "Tracking Level: 6DOF") &&
                strstr(line, "PT=1, PV=1, OT=1, OV=1");
            s.rotation_only = timed && strstr(line, "Tracking Level: 3DOF") &&
                strstr(line, "PT=0, PV=0, OT=1, OV=1");
        }
        if (!strncmp(line, "Engine State: ", 14))
            s.running = !strncmp(line + 14, "Running", 7);
        if (!s.dump) sscanf(line, "Dump Timestamp: %lf", &s.dump);
        long long count;
        if (s.frames < 0 && sscanf(line, "Total Frame Count: %lld", &count) == 1)
            s.frames = count;
        if (s.imu < 0 && sscanf(line, "Total Sample Count: %lld", &count) == 1)
            s.imu = count;
    }
    fclose(stream);
    return nullptr;
}

// Only this low-frequency worker can block in dump. No binder calls from the
// pose loop, no snapshots written to disk, no retry threads on a stalled peer.
TrackingSample ReadProgress() {
    const auto mount = MountEpoch(), gen = TrackingGeneration();
    if (!mount || !gen) return {};
    using Check = AIBinder* (*)(const char*);
    static const auto check = reinterpret_cast<Check>(dlsym(RTLD_DEFAULT, "AServiceManager_checkService"));
    if (!check) return {};
    auto* service = check("TrackingService");
    if (!service) return {};
    int fds[2];
    TrackingSample s{};
    if (pipe2(fds, O_CLOEXEC) == 0) {
        DumpReader reader{fds[0], {}};
        pthread_t worker;
        if (!pthread_create(&worker, nullptr, DrainTracking, &reader)) {
            const auto status = AIBinder_dump(service, fds[1], nullptr, 0);
            close(fds[1]);
            pthread_join(worker, nullptr);
            if (!status && mount == MountEpoch() && gen == TrackingGeneration()) {
                s = reader.sample;
                s.mount = mount;
                s.generation = gen;
                if (s.rotation_only && s.frames <= 0) s.iot_fault = ReadIotFault();
            }
        } else { close(fds[0]); close(fds[1]); }
    }
    AIBinder_decStrong(service);
    return s;
}

void* Monitor(void*) {
    TrackingProgress state;
    unsigned polls = 0;
    for (;;) {
        sleep(2);
        const auto s = ReadProgress();
        char budget[PROP_VALUE_MAX]{};
        __system_property_get("sys.vrx.tracking_budget", budget);
        const bool request = state.Observe(s, !strcmp(budget, "ready"));
        const bool changed = TrackingFrozen() != state.frozen;
        if (changed) ++head_epoch;
        if (changed || request || s.iot_fault || (++polls % 30 == 1 && MountEpoch()))
            __android_log_print(ANDROID_LOG_INFO, kTag,
                "progress running=%d valid=%d dump=%.3f head=%.3f frames=%lld imu=%lld frozen=%d consumed=%d rotation_only=%d iot_stall=%d",
                s.running, s.valid, s.dump, s.head, (long long)s.frames, (long long)s.imu,
                state.frozen, state.attempted, s.rotation_only, int(s.iot_fault != 0));
        if (request) {
            if (MountEpoch() != s.mount || TrackingGeneration() != s.generation ||
                    (s.iot_fault && ReadIotFault() != s.iot_fault)) {
                // The owner changed before we sent any request.
                state.attempted = false;
                state.Observe({}, false);
                continue;
            }
            const int rc = __system_property_set("sys.vrx.tracking_recovery", "1");
            __android_log_print(ANDROID_LOG_WARN, kTag, "tracking recovery requested rc=%d cause=%s",
                                rc, s.iot_fault ? "iot_first_frame_missing" :
                                s.rotation_only ? "image_counter_stalled" :
                                state.stalled_inputs ? "sensors_stalled" : "head_stalled");
        }
    }
}

bool PrepareQuestBinderProcess() {
    using SetMaxThreads = void (*)(size_t);
    using StartThreadPool = void (*)();
    struct Symbols {
        void* library = nullptr;
        SetMaxThreads set_max = nullptr;
        StartThreadPool start = nullptr;
    };
    static const Symbols symbols = [] {
        Symbols result;
        result.library = dlopen("libbinder_ndk.so", RTLD_NOW | RTLD_LOCAL);
        if (!result.library) return result;
        result.set_max = reinterpret_cast<SetMaxThreads>(
            dlsym(result.library, "ABinderProcess_setThreadPoolMaxThreadCount"));
        result.start = reinterpret_cast<StartThreadPool>(
            dlsym(result.library, "ABinderProcess_startThreadPool"));
        return result;
    }();
    if (!symbols.set_max || !symbols.start) return false;
    static std::once_flag started;
    std::call_once(started, [&] {
        symbols.set_max(4);
        symbols.start();
    });
    return true;
}

using android::hardware::Parcel;
using android::hardware::Status;
using android::hardware::IBinder;
using android::hardware::readFromParcel;
using android::hidl::base::V1_0::IBase;

uint64_t NowNs() {
    timespec value{};
    return clock_gettime(CLOCK_MONOTONIC, &value) ? 0
        : uint64_t(value.tv_sec) * 1'000'000'000ULL + value.tv_nsec;
}

class QvrHeadClient {
public:
    ~QvrHeadClient() { Close(); }

    int Connect() {
        if (binder_ && death_ && !death_->dead.load()) return 0;
        Close();
        const uint64_t now = NowNs();
        if (!now || now < next_retry_ns_) return -ENOTCONN;
        const auto manager = android::hardware::defaultServiceManager();
        if (!manager) return Fail(-ENODEV, now);
        auto result = manager->get(qvr::kInterfaceDescriptor, "default");
        if (!result.isOk())
            return Fail(result.isDeadObject() ? -EPIPE : -EIO, now);
        android::sp<IBase> service = result;
        if (!service) return Fail(-ENODEV, now);
        android::sp<IBinder> binder = android::hardware::toBinder(service);
        if (!binder) return Fail(-ENODEV, now);
        android::sp<Death> death = new Death();
        if (binder->linkToDeath(death) != android::OK)
            return Fail(-EIO, now);
        binder_ = binder;
        death_ = death;
        return 0;
    }

    void Close() {
        if (binder_ && death_)
            binder_->unlinkToDeath(death_);
        binder_.clear();
        death_.clear();
    }

    int Read(uint64_t target_ns, HeadPose3D& lenovo_world_from_head,
             uint64_t& captured_ns) {
        int connected = Connect();
        if (connected) return connected;
        const uint32_t sequence = ++sequence_;
        const auto request = qvr::Encode(qvr::SampleRequest{
            sequence, static_cast<int64_t>(target_ns)});
        Parcel parcel;
        int result = parcel.writeInterfaceToken(qvr::kInterfaceDescriptor);
        if (!result) result = parcel.write(request.data(), request.size());
        Parcel reply;
        if (!result)
            result = binder_->transact(
                qvr::kSampleTransaction, parcel, &reply, 0);
        if (result) {
            Close();
            next_retry_ns_ = NowNs() + kReconnectDelayNs;
            return result == android::DEAD_OBJECT ? -EPIPE : -EIO;
        }
        Status status;
        result = readFromParcel(&status, reply);
        if (result || !status.isOk()) {
            const int transport = status.transactionError();
            Close();
            next_retry_ns_ = NowNs() + kReconnectDelayNs;
            return transport && transport != android::OK ? transport : -EIO;
        }
        std::array<uint8_t, qvr::kResponseBytes> raw{};
        result = reply.read(raw.data(), raw.size());
        if (result || reply.dataAvail()) {
            Close();
            return -EPROTO;
        }
        qvr::SampleResponse response{};
        result = qvr::Parse(raw, response);
        if (result) {
            Close();
            return result;
        }
        if (response.status != 0) return response.status;
        if (!qvr::ValidSample(response, sequence, target_ns)) {
            Close();
            return -EPROTO;
        }
        lenovo_world_from_head = {response.rotation, response.position};
        captured_ns = static_cast<uint64_t>(response.captured_ns);
        return 0;
    }

private:
    int Fail(int error, uint64_t now) {
        next_retry_ns_ = now + kReconnectDelayNs;
        return error;
    }

    struct Death final : IBinder::DeathRecipient {
        std::atomic<bool> dead{false};
        void binderDied(const android::wp<IBinder>&) override {
            dead.store(true);
        }
    };

    android::sp<IBinder> binder_;
    android::sp<Death> death_;
    uint32_t sequence_ = 0;
    uint64_t next_retry_ns_ = 0;
};

}  // namespace

struct ControllerHeadReader::Impl {
    using CreateTracker = void* (*)(uint64_t);
    using ReadTracker = bool (*)(void*, float, float*, float*, float*,
                                 float*, float*, float*, float*);
    using DestroyTracker = void (*)(uint64_t, void*);

    void* head_library = nullptr;
    CreateTracker create = nullptr;
    ReadTracker read = nullptr;
    DestroyTracker destroy = nullptr;
    void* quest = nullptr;
    uint64_t version = 0;
    uint64_t next_quest_retry_ns = 0;
    uint64_t last_quest_log_ns = 0;
    uint64_t sample_unavailable = 0;
    uint64_t quest_failures = 0;
    uint64_t quest_invalid = 0;
    uint64_t qvr_failures = 0;
    uint64_t sample_valid = 0;
    QvrHeadClient qvr;

    TrackingSession session{};
    int ResetSession(const char* reason) {
        StopQuest();
        next_quest_retry_ns = 0;
        last_quest_log_ns = 0;
        __android_log_print(ANDROID_LOG_WARN, kTag, "head session reset reason=%s", reason);
        return ControllerHeadReader::SessionReset;
    }
    int StartQuest() {
        if (quest && read && destroy) return 0;
        if (!TrackingGeneration()) return -ENODATA;
        if (!head_library) {
            head_library = dlopen("libheadtracker.oculus.so", RTLD_NOW | RTLD_LOCAL);
            if (!head_library) return -ENOENT;
            create = reinterpret_cast<CreateTracker>(dlsym(head_library, "createHeadTracker"));
            read = reinterpret_cast<ReadTracker>(dlsym(head_library, "getHeadTrackerState"));
            destroy = reinterpret_cast<DestroyTracker>(dlsym(head_library, "destroyHeadTracker"));
            if (!create || !read || !destroy) {
                dlclose(head_library);
                head_library = nullptr;
                create = nullptr;
                read = nullptr;
                destroy = nullptr;
                return -ENOSYS;
            }
        }
        for (uint64_t candidate : {uint64_t{8}, uint64_t{9}}) {
            quest = create(candidate);
            if (quest) {
                version = candidate;
                next_quest_retry_ns = 0;
                __android_log_print(ANDROID_LOG_INFO, kTag,
                                    "Quest headtracker version=%llu tracking_service=running",
                                    (unsigned long long)version);
                return 0;
            }
        }
        return -EACCES;
    }

    void StopQuest() {
        if (quest && destroy) destroy(version, quest);
        quest = nullptr;
        version = 0;
    }

    void Stop() {
        qvr.Close();
        session = {};
        StopQuest();
        if (head_library) dlclose(head_library);
        head_library = nullptr;
        create = nullptr;
        read = nullptr;
        destroy = nullptr;
        next_quest_retry_ns = 0;
        last_quest_log_ns = 0;
        sample_unavailable = 0;
        quest_failures = 0;
        quest_invalid = 0;
        qvr_failures = 0;
        sample_valid = 0;
    }
};

ControllerHeadReader::ControllerHeadReader() : impl_(std::make_unique<Impl>()) {}
ControllerHeadReader::~ControllerHeadReader() { Stop(); }

int ControllerHeadReader::Start() {
    // libmemorybrokerclient keeps its TrackingServiceClient in thread-local
    // state. Create and read the Quest tracker on the same Sample thread.
    const bool binder = PrepareQuestBinderProcess();
    __android_log_print(ANDROID_LOG_INFO, kTag,
                        "Quest binder process prepared=%d; headtracker deferred to sample thread",
                        binder ? 1 : 0);
    const int qvr = impl_->qvr.Connect();
    if (qvr)
        __android_log_print(ANDROID_LOG_WARN, kTag,
                            "QVR head helper not connected result=%d", qvr);
    return qvr;
}

uint64_t TrackingEpoch() { return head_epoch.load(); }
bool TrackingFrozen() { return (TrackingEpoch() & 1) != 0; }

void StartTrackingMonitor() {
    pthread_t worker;
    if (!pthread_create(&worker, nullptr, Monitor, nullptr)) pthread_detach(worker);
    else __android_log_print(ANDROID_LOG_WARN, kTag, "tracking progress unavailable");
}

void ControllerHeadReader::Stop() { impl_->Stop(); }

void ControllerHeadReader::ProbeMountedQvr(uint64_t now) {
    if (!now || !MountEpoch()) return;
    HeadPose3D unused{};
    uint64_t captured = 0;
    const int status = impl_->qvr.Read(now, unused, captured);
    if (status && __android_log_is_loggable(ANDROID_LOG_DEBUG, "VrxCompat", ANDROID_LOG_INFO))
        __android_log_print(ANDROID_LOG_WARN, kTag, "QVR before controller pose result=%d", status);
}

int ControllerHeadReader::Sample(uint64_t target_ns, HeadPose3D& quest_from_head,
                                 HeadPose3D& lenovo_world_from_head) {
    if (!target_ns) return -EINVAL;
    if (TrackingFrozen()) return Frozen;
    const uint64_t now = NowNs();
    const auto generation = TrackingGeneration();
    if (impl_->session.Changed(generation)) return impl_->ResetSession("service_changed");
    if (!generation) {
        const uint64_t count = ++impl_->sample_unavailable;
        if (count <= 3 || count % 600 == 0)
            __android_log_print(ANDROID_LOG_WARN, kTag,
                                "head sample tracking_service_down count=%llu target_ns=%llu",
                                (unsigned long long)count,
                                (unsigned long long)target_ns);
        return -ENODATA;
    }
    if (!impl_->read || !impl_->quest) {
        if (now && now < impl_->next_quest_retry_ns) {
            const uint64_t count = ++impl_->sample_unavailable;
            if (count <= 3 || count % 600 == 0)
                __android_log_print(ANDROID_LOG_WARN, kTag,
                                    "head sample unavailable count=%llu target_ns=%llu",
                                    (unsigned long long)count,
                                    (unsigned long long)target_ns);
            return -ENODATA;
        }
        impl_->next_quest_retry_ns = now + kQuestRetryDelayNs;
        const int ready = impl_->StartQuest();
        if (ready) {
            if (!impl_->last_quest_log_ns || now - impl_->last_quest_log_ns >= 5'000'000'000ULL) {
                impl_->last_quest_log_ns = now;
                __android_log_print(ANDROID_LOG_WARN, kTag,
                                    "Quest headtracker retry result=%d", ready);
            }
            return -ENODATA;
        }
    }
    const float seconds = static_cast<float>(double(target_ns) / 1e9);
    float px = 0, py = 0, pz = 0, qx = 0, qy = 0, qz = 0, qw = 0;
    if (!impl_->read(impl_->quest, seconds, &px, &py, &pz,
                     &qx, &qy, &qz, &qw)) {
        const uint64_t count = ++impl_->quest_failures;
        if (impl_->session.Failed(now)) return impl_->ResetSession("read_failed");
        if (count <= 3 || count % 600 == 0)
            __android_log_print(ANDROID_LOG_WARN, kTag,
                                "head sample quest_failed count=%llu target_ns=%llu",
                                (unsigned long long)count,
                                (unsigned long long)target_ns);
        return -ENODATA;
    }
    quest_from_head = {{qx, qy, qz, qw}, {px, py, pz}};
    if (!ValidHeadPose(quest_from_head)) {
        const uint64_t count = ++impl_->quest_invalid;
        if (impl_->session.Failed(now)) return impl_->ResetSession("invalid_pose");
        if (count <= 3 || count % 600 == 0)
            __android_log_print(ANDROID_LOG_WARN, kTag,
                                "head sample quest_invalid count=%llu target_ns=%llu "
                                "pos=%.3f,%.3f,%.3f quat=%.3f,%.3f,%.3f,%.3f",
                                (unsigned long long)count,
                                (unsigned long long)target_ns,
                                double(px), double(py), double(pz),
                                double(qx), double(qy), double(qz), double(qw));
        return -EPROTO;
    }
    impl_->session.Healthy();
    uint64_t captured_ns = 0;
    const int qvr = impl_->qvr.Read(
        target_ns, lenovo_world_from_head, captured_ns);
    if (TrackingFrozen()) return Frozen;
    if (impl_->session.Changed(TrackingGeneration()))
        return impl_->ResetSession("changed_during_sample");
    if (qvr) {
        const uint64_t count = ++impl_->qvr_failures;
        if (count <= 3 || count % 600 == 0)
            __android_log_print(ANDROID_LOG_WARN, kTag,
                                "head sample qvr_failed result=%d count=%llu target_ns=%llu",
                                qvr, (unsigned long long)count,
                                (unsigned long long)target_ns);
        return qvr;
    }
    const uint64_t count = ++impl_->sample_valid;
    if (count <= 3 || count % 600 == 0)
        __android_log_print(ANDROID_LOG_INFO, kTag,
                            "head sample ok count=%llu target_ns=%llu "
                            "quest_head=%.3f,%.3f,%.3f lenovo_head=%.3f,%.3f,%.3f",
                            (unsigned long long)count,
                            (unsigned long long)target_ns,
                            double(px), double(py), double(pz),
                            double(lenovo_world_from_head.position[0]),
                            double(lenovo_world_from_head.position[1]),
                            double(lenovo_world_from_head.position[2]));
    return 0;
}

}  // namespace vrx
