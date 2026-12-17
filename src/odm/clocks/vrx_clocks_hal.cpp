#include "vrx_clock_source.h"
#include "vrx_clock_levels.h"

#include <android/hidl/base/1.0/IBase.h>
#include <android/log.h>
#include <hidl/HidlTransportSupport.h>

#include <algorithm>
#include <string>

namespace vendor::oculus::hardware::clocks::V1_0 {

// Reconstruct the v74 C++ interface declaration. Registration and parcel
// transport are supplied by the original vendor.oculus.hardware.clocks@1.0.so.
struct IClocks : public ::android::hidl::base::V1_0::IBase {
    using FrequencyCallback = std::function<void(const ::android::hardware::hidl_vec<int32_t>&)>;
    using Handle = ::android::hardware::hidl_handle;
    using Strings = ::android::hardware::hidl_vec<::android::hardware::hidl_string>;
    using DeathRecipient = ::android::sp<::android::hardware::hidl_death_recipient>;

    virtual ::android::hardware::Return<void> getAvailableCpuFrequencies(FrequencyCallback callback) = 0;
    virtual ::android::hardware::Return<void> getAvailableGpuFrequencies(FrequencyCallback callback) = 0;

    ::android::hardware::Return<void> interfaceChain(interfaceChain_cb callback) override;
    ::android::hardware::Return<void> debug(const Handle& fd, const Strings& options) override;
    ::android::hardware::Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override;
    ::android::hardware::Return<void> getHashChain(getHashChain_cb callback) override;
    ::android::hardware::Return<void> setHALInstrumentation() override;
    ::android::hardware::Return<bool> linkToDeath(const DeathRecipient& recipient, uint64_t cookie) override;
    ::android::hardware::Return<void> ping() override;
    ::android::hardware::Return<void> getDebugInfo(getDebugInfo_cb callback) override;
    ::android::hardware::Return<void> notifySyspropsChanged() override;
    ::android::hardware::Return<bool> unlinkToDeath(const DeathRecipient& recipient) override;

    ::android::status_t registerAsService(const std::string& name);
};

}  // namespace vendor::oculus::hardware::clocks::V1_0

namespace {

using android::hardware::hidl_vec;
using android::hardware::Return;
using vendor::oculus::hardware::clocks::V1_0::IClocks;

constexpr char tag[] = "VrxClocksHal";

template <typename Levels>
bool Supports(const vrx::DriverReading<std::vector<uint32_t>>& available, const Levels& levels) {
    return available.error == 0 &&
           std::all_of(levels.begin(), levels.end(), [&available](int32_t frequency) {
               return std::binary_search(available.value.begin(), available.value.end(),
                                         static_cast<uint32_t>(frequency));
           });
}

template <typename Levels>
hidl_vec<int32_t> ToHidl(const Levels& levels) {
    hidl_vec<int32_t> result;
    result.resize(levels.size());
    std::copy(levels.begin(), levels.end(), result.begin());
    return result;
}

class ClockService final : public IClocks {
public:
    Return<void> getAvailableCpuFrequencies(FrequencyCallback callback) override {
        callback(cpu_);
        if (!reported_cpu_) {
            __android_log_print(ANDROID_LOG_INFO, tag, "Served %zu CPU levels", cpu_.size());
            reported_cpu_ = true;
        }
        return {};
    }

    Return<void> getAvailableGpuFrequencies(FrequencyCallback callback) override {
        callback(gpu_);
        if (!reported_gpu_) {
            __android_log_print(ANDROID_LOG_INFO, tag, "Served %zu GPU levels", gpu_.size());
            reported_gpu_ = true;
        }
        return {};
    }

private:
    const hidl_vec<int32_t> cpu_ = ToHidl(vrx::quest_cpu_levels_khz);
    const hidl_vec<int32_t> gpu_ = ToHidl(vrx::quest_gpu_levels_hz);
    bool reported_cpu_ = false;
    bool reported_gpu_ = false;
};

}  // namespace

int main() {
    const auto policies = vrx::ReadCpuClockPolicies();
    const auto policy = std::find_if(policies.value.begin(), policies.value.end(), [](const auto& entry) {
        return entry.id == vrx::quest_cpu_policy;
    });
    if (policies.error != 0 || policy == policies.value.end()
            || !Supports(policy->available_khz, vrx::quest_cpu_levels_khz)) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "VRX CPU policy does not support the requested Quest levels");
        return 1;
    }
    if (!Supports(vrx::ReadGpuClocks().available_hz, vrx::quest_gpu_levels_hz)) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "VRX KGSL does not support the requested Quest levels");
        return 1;
    }

    android::hardware::configureRpcThreadpool(1, true);
    const android::sp<ClockService> service = new ClockService;
    const auto result = service->registerAsService("default");
    if (result != android::OK) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "IClocks registration failed: %d", result);
        return 1;
    }
    __android_log_write(ANDROID_LOG_INFO, tag, "IClocks available with the VRX-verified CPU and GPU level tables");
    android::hardware::joinRpcThreadpool();
    return 1;
}
