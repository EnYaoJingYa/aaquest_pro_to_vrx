// Vendor-side v74 FMQ provider. One physical capture, one queue per consumer.
#include "vrx_ssc.h"

#include "vrx_sensor_types.h"
#include <android/log.h>
#include <fmq/MessageQueue.h>
#include <hidl/HidlTransportSupport.h>
#include <hwbinder/IPCThreadState.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <list>
#include <mutex>
#include <string>
#include <unistd.h>

namespace vendor::oculus::hardware::sensors::V1_0 {
enum class StreamCommand : uint32_t { start = 0, stop = 1, release = 2 };

struct ImuData { VrxImuPacket packet; };
struct MotionSensorProperties {
    hidl_string model;
    hidl_string description;
    hidl_string factory;
    hidl_string online;
    float sample_rate;
};
struct MotionStreamProperties { uint32_t field0_millihz; uint32_t field1_millihz; };
using ImuDescriptor = ::android::hardware::MQDescriptor<ImuData,
    ::android::hardware::kSynchronizedReadWrite>;

struct IImu : IBase {
    using PropertiesCallback = std::function<void(Result, const MotionSensorProperties&)>;
    virtual Return<void> getProperties(PropertiesCallback callback) = 0;
    virtual Return<Result> prepareStream(const ImuDescriptor&, const sp<ISensorClient>&,
                                         const FmqConfig&) = 0;
    virtual Return<Result> streamControl(const sp<ISensorClient>&, StreamCommand) = 0;
    virtual Return<Result> configureStream(const MotionStreamProperties&) = 0;
    Return<void> interfaceChain(interfaceChain_cb callback) override;
    Return<void> debug(const hidl_handle&, const hidl_vec<hidl_string>&) override;
    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override;
    Return<void> getHashChain(getHashChain_cb callback) override;
    Return<void> setHALInstrumentation() override;
    Return<bool> linkToDeath(const sp<::android::hardware::hidl_death_recipient>&, uint64_t) override;
    Return<void> ping() override;
    Return<void> getDebugInfo(getDebugInfo_cb callback) override;
    Return<void> notifySyspropsChanged() override;
    Return<bool> unlinkToDeath(const sp<::android::hardware::hidl_death_recipient>&) override;
    static sp<IImu> tryGetService(const std::string& name, bool getStub);
    ::android::status_t registerAsService(const std::string& name);
};
static_assert(sizeof(ImuData) == 72 && alignof(ImuData) == 8);
static_assert(sizeof(MotionSensorProperties) == 72);
static_assert(offsetof(MotionSensorProperties, sample_rate) == 64);
static_assert(sizeof(MotionStreamProperties) == 8);
} // namespace vendor::oculus::hardware::sensors::V1_0


namespace {
using namespace vendor::oculus::hardware::sensors::V1_0;
using android::hardware::interfacesEqual;
using android::hardware::IPCThreadState;
using android::hardware::hidl_death_recipient;
using Queue = android::hardware::MessageQueue<ImuData, android::hardware::kSynchronizedReadWrite>;
constexpr char tag[] = "VrxImu";

struct Consumer {
    sp<ISensorClient> client;
    sp<hidl_death_recipient> death;
    uint64_t id;
    int32_t pid;
    uint32_t uid;
    std::unique_ptr<Queue> queue;
    vrx::QueueSignal signal;
    bool running = false;
    uint64_t missed = 0;

    bool caller() const {
        auto* thread = IPCThreadState::self();
        return thread->getCallingPid() == pid && thread->getCallingUid() == uid;
    }
};

class ImuService final : public IImu {
    const vrx::ImuDevice device;
    const std::string calibration;
    std::mutex control, data;
    uint64_t next_id = 0;
    std::list<Consumer> clients;
    std::unique_ptr<vrx::Session> session;

    struct Death final : hidl_death_recipient {
        explicit Death(ImuService* owner) : parent(owner) {}
        android::wp<ImuService> parent;

        void serviceDied(uint64_t cookie, const android::wp<IBase>&) override {
            if (auto service = parent.promote()) service->remove(cookie);
        }
    };

    void remove(uint64_t id) {
        std::lock_guard hold(control);
        {
            std::lock_guard lock(data);
            clients.remove_if([id](const auto& c) { return c.id == id; });
        }
        close_idle();
    }

    void close_idle() {
        {
            std::lock_guard lock(data);
            if (std::any_of(clients.begin(), clients.end(), [](const auto& c) { return c.running; })) return;
        }
        // Closing SSC waits for callbacks. Never hold the publication mutex here.
        session.reset();
    }

    void publish(const VrxImuPacket& packet) {
        std::lock_guard lock(data);
        ImuData item{packet};
        for (auto& c : clients) {
            if (!c.running) continue;
            const bool written = c.queue->write(&item, 1);
            const bool notified = written ? c.signal.published() : c.signal.retry();
            if (!written || !notified) {
                ++c.missed;
                if (!(c.missed & (c.missed-1)))
                    __android_log_print(ANDROID_LOG_WARN, tag, "queue %llu delivery failures=%llu",
                                        static_cast<unsigned long long>(c.id),
                                        static_cast<unsigned long long>(c.missed));
            }
        }
    }

public:
    ImuService(vrx::ImuDevice input, std::string profile) : device(input), calibration(std::move(profile)) {}

    Return<void> getProperties(PropertiesCallback send) override {
        MotionSensorProperties properties{};
        properties.model = "icm4x6xx";
        properties.description = "HMD IMU";
        properties.factory = calibration;
        properties.online = "";
        properties.sample_rate = device.motion_hz;
        send(Result::success, properties);
        return {};
    }

    Return<Result> prepareStream(const ImuDescriptor& descriptor, const sp<ISensorClient>& client,
                                 const FmqConfig& config) override {
        if (!client) return Result::invalid_client;
        if (!vrx::QueueSignal::valid(config) ||
            !descriptor.isHandleValid() ||
            descriptor.getFlags() != android::hardware::kSynchronizedReadWrite ||
            descriptor.getQuantum() != sizeof(ImuData)) return Result::invalid_request;
        std::lock_guard hold(control);
        std::list<Consumer> pending;
        Consumer& c = pending.emplace_back();
        c.queue = std::make_unique<Queue>(descriptor, false);
        if (!c.queue->isValid() || !c.queue->getQuantumCount()) return Result::invalid_request;
        if (!c.signal.attach(config)) return Result::error;
        c.client = client;
        c.death = new Death(this);
        c.id = ++next_id;
        c.pid = IPCThreadState::self()->getCallingPid();
        c.uid = IPCThreadState::self()->getCallingUid();
        {
            std::lock_guard lock(data);
            if (clients.size() >= 16) return Result::error;
            for (const auto& active : clients)
                if (interfacesEqual(client, active.client)) return Result::invalid_client;
        }
        auto linked = client->linkToDeath(c.death, c.id);
        if (!linked.isOk() || !bool(linked)) return Result::error;
        std::lock_guard lock(data);
        clients.splice(clients.end(), pending);
        return Result::success;
    }

    Return<Result> configureStream(const MotionStreamProperties& requested) override {
        std::lock_guard hold(control);
        std::lock_guard lock(data);
        if (std::none_of(clients.begin(), clients.end(), [](auto& c) { return c.caller(); }))
            return Result::invalid_client;
        const uint32_t rate = static_cast<uint32_t>(device.motion_hz * 1000 + 0.5f);
        for (const uint32_t value : {requested.field0_millihz, requested.field1_millihz}) {
            if (value && value != rate) {
                __android_log_print(ANDROID_LOG_WARN, tag, "unsupported mHz=%u offered=%u", value, rate);
                return Result::invalid_request;
            }
        }
        return Result::success;
    }

    Return<Result> streamControl(const sp<ISensorClient>& client, StreamCommand command) override {
        if (!client) return Result::invalid_client;
        std::lock_guard hold(control);
        std::unique_lock lock(data);
        auto it = std::find_if(clients.begin(), clients.end(), [&](auto& c) {
            return c.caller() && interfacesEqual(c.client, client);
        });
        if (it == clients.end()) return Result::invalid_client;
        if (command == StreamCommand::start) {
            // Capture invokes publish while holding the SSC mutex. Drop the
            // publication lock before checking it. Control pins the client.
            lock.unlock();
            if (session && !session->live()) {
                __android_log_print(ANDROID_LOG_ERROR, tag, "start rejected: SSC stream failed or stale");
                return Result::error;
            }
            lock.lock();
            if (it->running) return Result::no_change;
            it->running = true;
            lock.unlock();
            if (!session) session = vrx::start_imu(device, [this](const auto& p) { publish(p); });
            if (!session) {
                lock.lock();
                it->running = false;
                return Result::error;
            }
            return Result::success;
        }
        if (command != StreamCommand::stop && command != StreamCommand::release)
            return Result::invalid_request;
        it->running = false;
        sp<hidl_death_recipient> death;
        if (command == StreamCommand::release) {
            death = it->death;
            clients.erase(it);
        }
        lock.unlock();
        if (death && !client->unlinkToDeath(death).isOk())
            __android_log_print(ANDROID_LOG_WARN, tag, "unlink failed");
        close_idle();
        return Result::success;
    }
};
}  // namespace

int main() {
    std::FILE* file = std::fopen("/vendor/etc/vrx-imu.json", "re");
    if (!file) return 1;
    std::string profile(65536, '\0');
    const size_t count = std::fread(profile.data(), 1, profile.size(), file);
    const bool valid = count && count < profile.size() && std::feof(file) && !std::ferror(file);
    std::fclose(file);
    if (!valid) return 2;
    profile.resize(count);
    vrx::ImuDevice device{};
    bool discovered = false;
    for (unsigned attempt = 1; attempt <= 20; ++attempt) {
        discovered = vrx::discover_imu(device);
        if (discovered) break;
        __android_log_print(ANDROID_LOG_WARN, tag,
                            "SSC IMU discovery attempt=%u failed; retrying", attempt);
        usleep(250000);
    }
    if (!discovered) return 3;
    android::hardware::configureRpcThreadpool(4, true);
    sp<ImuService> service = new ImuService(device, std::move(profile));
    if (IImu::tryGetService("default", false) || service->registerAsService("default") != android::OK)
        return 4;
    __android_log_print(ANDROID_LOG_INFO, tag, "IImu registered Hz=%g temperature Hz=%g",
                        device.motion_hz, device.temperature_hz);
    android::hardware::joinRpcThreadpool();
    return 5;
}
