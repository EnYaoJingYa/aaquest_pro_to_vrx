#include <android/hidl/base/1.0/IBase.h>
#include <android/log.h>
#include <android/looper.h>
#include <android/sensor.h>
#include <hidl/HidlTransportSupport.h>
#ifdef VRX_START_TRACKING_ON_MOUNT
#include <sys/system_properties.h>
#endif

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstring>
#include <mutex>
#include <optional>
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

using android::sp;
using android::hardware::interfacesEqual;
using android::hardware::Return;
using vendor::oculus::hardware::sensors_java::V1_0::IPowerstate;
using vendor::oculus::hardware::sensors_java::V1_0::IPowerstateCallback;
using vendor::oculus::hardware::sensors_java::V1_0::PowerstateEvent;
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;
constexpr char tag[] = "VrxPowerstate";
#ifdef VRX_START_TRACKING_ON_MOUNT
constexpr char mount_property[] = "sys.vrx.head_mounted";
#endif
// In the v74 platform libandroid the ASensor handle is android::Sensor*.
// The NDK omits its range accessor. Use the platform accessor without
// interpreting the object layout.
extern "C" float PlatformSensorMaxRange(const ASensor* sensor) asm("_ZNK7android6Sensor11getMaxValueEv");

class PowerstateService final : public IPowerstate {
public:
    Return<void> registerPowerstateCallback(const sp<IPowerstateCallback>& callback) override {
        if (callback) {
            const std::lock_guard<std::mutex> guard(lock_);
            const auto found = std::find_if(listeners_.begin(), listeners_.end(), [&](const Listener& listener) {
                return interfacesEqual(listener.callback, callback);
            });
            if (found == listeners_.end()) {
                // MountSensor marks itself listening after the synchronous
                // registration returns. Deliver the initial event on the sensor loop.
                listeners_.push_back({callback, std::nullopt, Clock::now() + 100ms});
            }
        }
        return {};
    }

    Return<void> unregisterPowerstateCallback(const sp<IPowerstateCallback>& callback) override {
        const std::lock_guard<std::mutex> guard(lock_);
        listeners_.erase(std::remove_if(listeners_.begin(), listeners_.end(), [&](const Listener& listener) {
            return interfacesEqual(listener.callback, callback);
        }), listeners_.end());
        return {};
    }

    bool HasListener() {
        const std::lock_guard<std::mutex> guard(lock_);
        return !listeners_.empty();
    }

    void Deliver(PowerstateEvent event) {
        std::vector<sp<IPowerstateCallback>> recipients;
        {
            const std::lock_guard<std::mutex> guard(lock_);
            const auto now = Clock::now();
            for (auto& listener : listeners_) {
                if (now >= listener.send_after && listener.received != event) {
                    listener.received = event;
                    recipients.push_back(listener.callback);
                }
            }
        }
        for (const auto& callback : recipients) {
            const auto status = callback->notifyPowerstateEvent(event);
            if (!status.isOk()) {
                __android_log_print(ANDROID_LOG_WARN, tag, "Proximity callback failed: %s",
                                    status.description().c_str());
                unregisterPowerstateCallback(callback).isOk();
            }
        }
    }

private:
    struct Listener {
        sp<IPowerstateCallback> callback;
        std::optional<PowerstateEvent> received;
        Clock::time_point send_after;
    };

    std::mutex lock_;
    std::vector<Listener> listeners_;
};

int ForwardProximity(const sp<PowerstateService>& service) {
    ALooper* looper = ALooper_prepare(ALOOPER_PREPARE_ALLOW_NON_CALLBACKS);
    if (!looper) {
        return 2;
    }
    while (!service->HasListener()) {
        ALooper_pollOnce(250, nullptr, nullptr, nullptr);
    }
    ASensorManager* manager = ASensorManager_getInstanceForPackage("android");
    const ASensor* sensor = manager
        ? ASensorManager_getDefaultSensorEx(manager, ASENSOR_TYPE_PROXIMITY, true) : nullptr;
    if (!sensor || !ASensor_isWakeUpSensor(sensor)) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "Lenovo wake-up proximity sensor is unavailable");
        return 3;
    }
    const float range = PlatformSensorMaxRange(sensor);
    if (!std::isfinite(range) || range <= 0) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "Lenovo proximity sensor reports an invalid range");
        return 3;
    }
    ASensorEventQueue* queue = ASensorManager_createEventQueue(manager, looper, 1, nullptr, nullptr);
    if (!queue || ASensorEventQueue_enableSensor(queue, sensor) != 0) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "Failed to subscribe to Lenovo proximity sensor");
        return 4;
    }
    __android_log_print(ANDROID_LOG_INFO, tag, "Subscribed to %s (range %.3f)",
                        ASensor_getName(sensor), range);
#ifdef VRX_DUAL_PROXIMITY
    const int wake_handle = ASensor_getHandle(sensor);
    int secondary_handle = -1;
    const ASensor* secondary = ASensorManager_getDefaultSensorEx(manager, ASENSOR_TYPE_PROXIMITY, false);
    if (secondary && !ASensor_isWakeUpSensor(secondary) &&
            std::strcmp(ASensor_getName(sensor), "rpr0521rs Proximity Sensor Wakeup") == 0 &&
            std::strcmp(ASensor_getName(secondary), "rpr0521rs Proximity Sensor Non-wakeup") == 0 &&
            std::strcmp(ASensor_getVendor(sensor), ASensor_getVendor(secondary)) == 0 &&
            PlatformSensorMaxRange(secondary) == range && ASensor_getHandle(secondary) != wake_handle &&
            ASensorEventQueue_enableSensor(queue, secondary) == 0) {
        secondary_handle = ASensor_getHandle(secondary);
        __android_log_print(ANDROID_LOG_INFO, tag, "Subscribed to %s (handle %#x)",
                            ASensor_getName(secondary), secondary_handle);
    }
    int64_t latest_timestamp = 0;
    bool latest_wakeup = false;
    std::optional<float> wake_distance;
    std::optional<float> secondary_distance;
#endif
    std::optional<PowerstateEvent> latest;
    for (;;) {
        const int ready = ALooper_pollOnce(100, nullptr, nullptr, nullptr);
        if (ready == ALOOPER_POLL_ERROR) {
            break;
        }
        if (ready != 1) {
            if (latest) {
                service->Deliver(*latest);
            }
            continue;
        }
        ASensorEvent sample{};
        ssize_t count;
        while ((count = ASensorEventQueue_getEvents(queue, &sample, 1)) == 1) {
            const float distance = sample.distance;
            if (sample.type != ASENSOR_TYPE_PROXIMITY || !std::isfinite(distance) || distance < 0) {
                continue;
            }
#ifdef VRX_DUAL_PROXIMITY
            const bool wakeup = sample.sensor == wake_handle;
            if (sample.timestamp <= 0 || (!wakeup &&
                    (secondary_handle < 0 || sample.sensor != secondary_handle))) {
                continue;
            }
            auto& channel_distance = wakeup ? wake_distance : secondary_distance;
            if (channel_distance != distance) {
                __android_log_print(ANDROID_LOG_INFO, tag, "Proximity channel %#x distance %.3f",
                                    sample.sensor, distance);
                channel_distance = distance;
            }
            // Both channels report the same physical sensor. A queued older
            // event must not undo a newer transition from the other channel.
            if (sample.timestamp < latest_timestamp ||
                    (sample.timestamp == latest_timestamp && (latest_wakeup || !wakeup))) {
                continue;
            }
            latest_timestamp = sample.timestamp;
            latest_wakeup = wakeup;
#endif
            const auto event = distance < std::min(range, 5.0f)
                ? PowerstateEvent::proximity_on : PowerstateEvent::proximity_off;
            if (latest != event) {
                __android_log_print(ANDROID_LOG_INFO, tag, "Proximity distance %.3f, event %d",
                                    distance, static_cast<int>(event));
                latest = event;
#ifdef VRX_START_TRACKING_ON_MOUNT
                const char* mounted = event == PowerstateEvent::proximity_on ? "1" : "0";
                if (__system_property_set(mount_property, mounted) != 0) {
                    __android_log_write(ANDROID_LOG_ERROR, tag, "Could not update the tracking mount signal");
                }
#endif
            }
            service->Deliver(event);
        }
        if (count < 0 && count != -EAGAIN) {
            break;
        }
    }
    ASensorManager_destroyEventQueue(manager, queue);
    return 5;
}

}  // namespace

int main() {
    android::hardware::configureRpcThreadpool(2, false);
    const sp<PowerstateService> service = new PowerstateService;
    const auto status = service->registerAsService("default");
    if (status != android::OK) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "Failed to register IPowerstate: %d", status);
        return 1;
    }
    __android_log_write(ANDROID_LOG_INFO, tag, "Registered Quest IPowerstate");
    return ForwardProximity(service);
}
