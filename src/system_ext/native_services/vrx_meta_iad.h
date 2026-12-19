#pragma once
#include "vrx_meta_imu.h"

namespace vendor::oculus::hardware::sensors::V1_0 {
// v74 split-panel variant. Distances are metres. The tag is a byte with
// three bytes of ABI padding before the aligned payload.
struct IadProperties {
    uint8_t tag;
    uint8_t alignment[3];
    float center, minimum_m, maximum_m;
    uint32_t mipi_padding_px;
    uint32_t reserved;
};
struct IadData { float distance_m; };
static_assert(sizeof(IadProperties) == 24 && offsetof(IadProperties, center) == 4 &&
              offsetof(IadProperties, mipi_padding_px) == 16 && sizeof(IadData) == 4);
using IadDescriptor = ::android::hardware::MQDescriptor<IadData,
    ::android::hardware::kSynchronizedReadWrite>;

struct IIad : IBase {
    using PropertiesCallback = std::function<void(const IadProperties&)>;
    virtual Return<void> getProperties(PropertiesCallback callback) = 0;
    virtual Return<Result> prepareStream(const IadDescriptor&, const sp<ISensorClient>&,
                                         const FmqConfig&) = 0;
    virtual Return<Result> streamControl(const sp<ISensorClient>&, StreamCommand) = 0;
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
    static sp<IIad> tryGetService(const std::string& name, bool getStub);
    ::android::status_t registerAsService(const std::string& name);
};
} // namespace vendor::oculus::hardware::sensors::V1_0
