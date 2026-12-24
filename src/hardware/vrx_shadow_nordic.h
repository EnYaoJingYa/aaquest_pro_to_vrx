#pragma once
#include <android/hidl/base/1.0/IBase.h>
#include <functional>
#include <stdint.h>
#include <string>

// The board ships the generated proxy but not its source header. Only the
// published INordic methods used below are named; transaction slots 1..25
// preserve the generated vtable layout.
namespace vendor::shadowcreator::hardware::nordic::V1_0 {
using ::android::hardware::Return;
using ::android::hardware::hidl_handle;
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::sp;

struct INordic : ::android::hidl::base::V1_0::IBase {
    using StringCallback = std::function<void(int32_t, const hidl_string&)>;
    static sp<INordic> getService(const std::string& name, bool getStub);
    virtual Return<void> reserved01() = 0;
    virtual Return<void> reserved02() = 0;
    virtual Return<void> reserved03() = 0;
    virtual Return<void> reserved04() = 0;
    virtual Return<void> reserved05() = 0;
    virtual Return<void> reserved06() = 0;
    virtual Return<void> reserved07() = 0;
    virtual Return<void> reserved08() = 0;
    virtual Return<void> reserved09() = 0;
    virtual Return<int32_t> Nordic_Get_Bind_State() = 0;
    virtual Return<void> reserved11() = 0;
    virtual Return<void> reserved12() = 0;
    virtual Return<void> reserved13() = 0;
    virtual Return<void> reserved14() = 0;
    virtual Return<void> reserved15() = 0;
    virtual Return<void> reserved16() = 0;
    virtual Return<void> Nordic_Get_SN(int32_t, StringCallback) = 0;
    virtual Return<int32_t> Nordic_Get_Connect_State() = 0;
    virtual Return<void> reserved19() = 0;
    virtual Return<void> reserved20() = 0;
    virtual Return<void> reserved21() = 0;
    virtual Return<void> reserved22() = 0;
    virtual Return<void> reserved23() = 0;
    virtual Return<void> reserved24() = 0;
    virtual Return<void> Nordic_Get_MAC(int32_t, StringCallback) = 0;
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
}  // namespace vendor::shadowcreator::hardware::nordic::V1_0

namespace vrx {
struct ShadowInventory {
    uint32_t mask = 0;
    uint8_t address[2][6]{};
    char serial[2][14]{};
};

int shadowInventory(ShadowInventory* output);
}  // namespace vrx
