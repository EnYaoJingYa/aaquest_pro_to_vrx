// v74 IPowerstate over the S1154 wake-up proximity sensor.
#include <android/hidl/base/1.0/IBase.h>
#include <android/log.h>
#include <android/looper.h>
#include <android/sensor.h>
#include <hidl/HidlTransportSupport.h>

#include <algorithm>
#include <cmath>
#include <mutex>
#include <vector>

namespace vendor::oculus::hardware::sensors_java::V1_0 {

using ::android::hardware::hidl_death_recipient;
using ::android::hardware::hidl_handle;
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::hardware::Return;
using ::android::hidl::base::V1_0::IBase;
using ::android::sp;

// v74 generated interfaces. The donor transport marshals the original
// callback objects, method IDs and hashes.
enum class PowerstateEvent : int32_t { proximity_on = 2, proximity_off = 3 };

struct IPowerstateCallback : IBase {
    virtual Return<void> notifyPowerstateEvent(PowerstateEvent value) = 0;
};

struct IPowerstate : IBase {
    virtual Return<void> registerPowerstateCallback(const sp<IPowerstateCallback>& callback) = 0;
    virtual Return<void> unregisterPowerstateCallback(const sp<IPowerstateCallback>& callback) = 0;

    virtual Return<bool> isMounted() = 0;
    virtual Return<bool> setBackoff(uint32_t value) = 0;
    virtual Return<void> setEnabled(bool enabled) = 0;

    static sp<IPowerstate> tryGetService(const std::string& name, bool stub);
    Return<void> interfaceChain(interfaceChain_cb callback) override;
    Return<void> debug(const hidl_handle& fd, const hidl_vec<hidl_string>& options) override;
    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override;
    Return<void> getHashChain(getHashChain_cb callback) override;
    Return<void> setHALInstrumentation() override;
    Return<bool> linkToDeath(const sp<hidl_death_recipient>& recipient, uint64_t cookie) override;
    Return<void> ping() override;
    Return<void> getDebugInfo(getDebugInfo_cb callback) override;
    Return<void> notifySyspropsChanged() override;
    Return<bool> unlinkToDeath(const sp<hidl_death_recipient>& recipient) override;
    ::android::status_t registerAsService(const std::string& name);
};

}  // namespace vendor::oculus::hardware::sensors_java::V1_0

namespace {
using namespace vendor::oculus::hardware::sensors_java::V1_0;
using android::hardware::interfacesEqual;

// Platform libandroid passes android::Sensor pointers through ASensor.
extern "C" float sensorRange(const ASensor*) asm("_ZNK7android6Sensor11getMaxValueEv");
constexpr char tag[] = "VrxWear";

struct Listener {
    sp<IPowerstateCallback> callback;
    uint64_t id;
    uint64_t delivered;
};

class WearService final : public IPowerstate {
    std::mutex lock;
    std::vector<Listener> listeners;
    uint64_t next_id = 0;
    uint64_t revision = 0;
    bool enabled = true;
    bool near = false;

public:
    Return<void> registerPowerstateCallback(const sp<IPowerstateCallback>& cb) override {
        if (!cb) return {};
        std::lock_guard guard(lock);
        for (const auto& row : listeners)
            if (interfacesEqual(row.callback, cb)) return {};
        // Deliver the first snapshot on the sensor loop, outside this RPC.
        listeners.push_back({cb, ++next_id, 0});
        return {};
    }

    Return<void> unregisterPowerstateCallback(const sp<IPowerstateCallback>& cb) override {
        std::lock_guard guard(lock);
        listeners.erase(std::remove_if(listeners.begin(), listeners.end(),
            [&](const auto& row) { return interfacesEqual(row.callback, cb); }), listeners.end());
        return {};
    }

    Return<bool> isMounted() override {
        std::lock_guard guard(lock);
        return near;
    }

    Return<bool> setBackoff(uint32_t) override {
        // The Pro v74 implementation declines this operation.
        return false;
    }

    Return<void> setEnabled(bool value) override {
        std::lock_guard guard(lock);
        if (value && !enabled && revision) ++revision;
        enabled = value;
        return {};
    }

    void observe(bool mounted) {
        std::lock_guard guard(lock);
        if (!revision || mounted != near) ++revision;
        near = mounted;
    }

    void dispatch() {
        std::unique_lock guard(lock);
        if (!enabled || !revision) return;
        const auto event = near ? PowerstateEvent::proximity_on : PowerstateEvent::proximity_off;
        const uint64_t snapshot = revision;
        const uint64_t end = next_id;
        for (;;) {
            auto it = std::find_if(listeners.begin(), listeners.end(),
                [&](const auto& row) { return row.id <= end && row.delivered != snapshot; });
            if (!enabled || revision != snapshot || it == listeners.end()) return;
            const auto cb = it->callback;
            const auto id = it->id;
            it->delivered = snapshot;
            guard.unlock();
            auto result = cb->notifyPowerstateEvent(event);
            guard.lock();
            if (!result.isOk()) {
                __android_log_print(ANDROID_LOG_WARN, tag, "callback failed: %s", result.description().c_str());
                listeners.erase(std::remove_if(listeners.begin(), listeners.end(),
                    [id](const auto& row) { return row.id == id; }), listeners.end());
            }
        }
    }
};

int listen(ASensorEventQueue* queue, int handle, float threshold) {
    sp<WearService> service = new WearService();
    int64_t last = 0;
    for (;;) {
        const int ready = ALooper_pollOnce(50, nullptr, nullptr, nullptr);
        if (ready == ALOOPER_POLL_ERROR) return 5;
        ASensorEvent e{};
        ssize_t count;
        while ((count = ASensorEventQueue_getEvents(queue, &e, 1)) > 0) {
            if (e.type != ASENSOR_TYPE_PROXIMITY || e.sensor != handle || e.timestamp <= last ||
                !std::isfinite(e.distance) || e.distance < 0) continue;
            service->observe(e.distance < threshold);
            if (!last) {
                if (IPowerstate::tryGetService("default", false) ||
                    service->registerAsService("default") != android::OK) return 6;
                __android_log_print(ANDROID_LOG_INFO, tag, "registered, handle=%d threshold=%g cm",
                                    handle, threshold);
            }
            last = e.timestamp;
            service->dispatch();
        }
        if (count < 0 && count != -EAGAIN) return 7;
        service->dispatch();
    }
}
}  // namespace

int main() {
    android::hardware::configureRpcThreadpool(3, false);
    auto* manager = ASensorManager_getInstanceForPackage("android");
    const auto* sensor = manager ?
        ASensorManager_getDefaultSensorEx(manager, ASENSOR_TYPE_PROXIMITY, true) : nullptr;
    if (!sensor || !ASensor_isWakeUpSensor(sensor)) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "wake-up proximity sensor unavailable");
        return 1;
    }
    const float range = sensorRange(sensor);
    const int handle = ASensor_getHandle(sensor);
    if (!std::isfinite(range) || range <= 0 || handle < 0) return 2;
    auto* loop = ALooper_prepare(ALOOPER_PREPARE_ALLOW_NON_CALLBACKS);
    auto* queue = loop ? ASensorManager_createEventQueue(manager, loop, 1, nullptr, nullptr) : nullptr;
    if (!queue) return 3;
    int status = 4;
    if (ASensorEventQueue_enableSensor(queue, sensor) == 0) {
        status = listen(queue, handle, std::min(5.0f, range));
        ASensorEventQueue_disableSensor(queue, sensor);
    }
    ASensorManager_destroyEventQueue(manager, queue);
    __android_log_print(ANDROID_LOG_ERROR, tag, "sensor loop stopped: %d", status);
    return status;
}
