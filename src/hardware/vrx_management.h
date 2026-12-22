#pragma once
#include "vrx_streaming_client.h"
#include "vrx_observation.h"
#include <functional>
#include <mutex>

namespace vendor::oculus::hardware::sensors::V1_0 {
// Wire layout in the v74 generated transport. The service copies these
// fields into a different in-process vector before filtering by slot.
struct AdvertisingControllerInfo {
    uint32_t type;
    uint32_t reserved;
    ControllerAddr address;
    char serial[16];
    uint8_t corrupt_app, assert_set, user_requested_dm, app_requested_dm;
    uint8_t radio_extension;
    uint8_t padding[3];
    uint32_t capabilities;
    uint32_t tail;
};
static_assert(sizeof(AdvertisingControllerInfo) == 48);
static_assert(offsetof(AdvertisingControllerInfo, address) == 8);
static_assert(offsetof(AdvertisingControllerInfo, serial) == 16);
static_assert(offsetof(AdvertisingControllerInfo, radio_extension) == 36);
static_assert(offsetof(AdvertisingControllerInfo, capabilities) == 40);

enum class ManagementResult : int32_t { success = 0, timeout = 1, error = 2 };
enum class ControllerType : int32_t;
struct IControllerManagementClient : IDisposable {
    struct FWUpdateCallbackConfig;  // unsupported, never inspected
    using Advertising = hidl_vec<AdvertisingControllerInfo>;
    using Callback = std::function<void(const Advertising&)>;
    virtual Return<void> getAdvertisingControllers(Callback) = 0;
    virtual Return<ManagementResult> enterDMM(const ControllerAddr&) = 0;
    virtual Return<ManagementResult> exitDMM(const ControllerAddr&) = 0;
    virtual Return<ManagementResult> pairController(const ControllerAddr&) = 0;
    virtual Return<ManagementResult> unpairController(const ControllerAddr&) = 0;
    virtual Return<ManagementResult> updateFirmware(const ControllerAddr&, ControllerType,
                                                   const FWUpdateCallbackConfig&) = 0;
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
};
}  // namespace vendor::oculus::hardware::sensors::V1_0

namespace vrx {
class NordicSession;
inline constexpr uint64_t kPairWindowNs = 120'000'000'000;

// A single foreground pairing action. Only the control thread may open
// and complete it. Binder workers copy a result, never touch the SPI slot.
class ManagementWindow final {
    using Candidate = ::vendor::oculus::hardware::sensors::V1_0::AdvertisingControllerInfo;
    using Status = ::vendor::oculus::hardware::sensors::V1_0::ManagementResult;
public:
    bool reserved();
    bool claim(uint64_t token);
    Status available(uint64_t token);
    bool scan(uint64_t token, Candidate& record);
    Status confirm(uint64_t token, uint64_t address, bool remove);
    void dispose(uint64_t token);

private:
    friend class NordicSession;
    bool begin(uint64_t token, uint64_t now, uint64_t removal, uint64_t duration);
    void clear();
    void publish(const VrxPairedControllerInfo& hand, uint64_t now);
    void removed(uint64_t now);
    bool attached();
    bool current(uint64_t token) const;
    bool expired() const;

    std::mutex lock;
    uint64_t operation = 0, started = 0, completed = 0, target = 0, window = 0;
    bool claimed = false, disposed = false, scanned = false, consumed = false;
    Candidate candidate{};
};
}  // namespace vrx
