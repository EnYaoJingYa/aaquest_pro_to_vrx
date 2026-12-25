#pragma once

#include <android/hidl/base/1.0/IBase.h>

#include <cstdint>
#include <functional>
#include <string>

namespace vendor::oculus::hardware::devicecert::V1_0 {
using ::android::hardware::Return;
using ::android::hardware::hidl_handle;
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::sp;
using ::android::hidl::base::V1_0::IBase;

// The v74 generated transport library is linked unmodified below this ABI.
// Method order and callback value categories therefore match its Bn binder.
struct IDeviceCert : IBase {
    using VerifyKeyCallback = std::function<void(int32_t, bool)>;
    using VerifyKeyForCurrentSecureStateCallback =
        std::function<void(int32_t, bool)>;
    using GetPublicKeyCallback =
        std::function<void(int32_t, const hidl_vec<uint8_t>&)>;
    using SignCallback =
        std::function<void(int32_t, const hidl_vec<uint8_t>&)>;
    using LoadCertificateCallback =
        std::function<void(int32_t, const hidl_vec<uint8_t>&)>;
    using GetDeviceLockStateCallback = std::function<void(int32_t, bool)>;
    using CreateNonceCallback =
        std::function<void(int32_t, const hidl_string&)>;
    using VerifyNonceCallback = std::function<void(int32_t, bool)>;
    using OvrtzAttestPayloadCallback =
        std::function<void(int32_t, const hidl_vec<uint8_t>&,
                           const hidl_vec<uint8_t>&)>;
    using OvrtzValidateDeviceCheckInTokenCallback =
        std::function<void(int32_t, bool)>;
    using AttestSecurityInfoWithPayloadCallback =
        std::function<void(int32_t, const hidl_vec<uint8_t>&,
                           const hidl_vec<uint8_t>&)>;

    virtual Return<int32_t> generateRsaKeyPair(const hidl_string& alias) = 0;
    virtual Return<int32_t> generateRsaKeyPairForCurrentSecureState(
        const hidl_string& alias) = 0;
    virtual Return<void> verifyKey(const hidl_string& alias,
                                   VerifyKeyCallback callback) = 0;
    virtual Return<void> verifyKeyForCurrentSecureState(
        const hidl_string& alias,
        VerifyKeyForCurrentSecureStateCallback callback) = 0;
    virtual Return<void> getPublicKey(const hidl_string& alias,
                                      const hidl_string& secure_state,
                                      GetPublicKeyCallback callback) = 0;
    virtual Return<void> sign(const hidl_string& alias,
                              const hidl_string& algorithm,
                              const hidl_vec<uint8_t>& digest,
                              SignCallback callback) = 0;
    virtual Return<void> loadCertificate(
        const hidl_string& alias, const hidl_string& secure_state,
        LoadCertificateCallback callback) = 0;
    virtual Return<int32_t> storeCertificate(
        const hidl_string& alias, const hidl_string& secure_state,
        const hidl_vec<uint8_t>& certificate) = 0;
    virtual Return<void> getDeviceLockState(
        GetDeviceLockStateCallback callback) = 0;
    virtual Return<int32_t> prototypeProvision(
        const hidl_string& alias, const hidl_vec<uint8_t>& encoded_key,
        const hidl_vec<uint8_t>& certificate,
        const hidl_vec<uint8_t>& certificate_chain) = 0;
    virtual Return<int32_t> removeInsecureDeviceIdentity() = 0;
    virtual Return<void> createNonce(
        const hidl_string& domain, int32_t ttl_seconds, bool one_time,
        int32_t length, CreateNonceCallback callback) = 0;
    virtual Return<void> verifyNonce(const hidl_string& domain,
                                     const hidl_string& nonce,
                                     VerifyNonceCallback callback) = 0;
    virtual Return<int32_t> invalidateNonce(const hidl_string& domain) = 0;
    virtual Return<void> ovrtzAttestPayload(
        const hidl_string& payload, const hidl_vec<uint8_t>& challenge,
        OvrtzAttestPayloadCallback callback) = 0;
    virtual Return<int32_t> ovrtzHandleDeviceCheckInToken(
        const hidl_vec<uint8_t>& token) = 0;
    virtual Return<void> ovrtzValidateDeviceCheckInToken(
        const hidl_vec<uint8_t>& token,
        OvrtzValidateDeviceCheckInTokenCallback callback) = 0;
    virtual Return<int32_t> ovrtzKeyBoxProvision(
        const hidl_vec<uint8_t>& keybox, bool force) = 0;
    virtual Return<int32_t> isKeyBoxProvisioned() = 0;
    virtual Return<int32_t> removeKeyBox() = 0;
    virtual Return<void> attestSecurityInfoWithPayload(
        const hidl_string& payload,
        AttestSecurityInfoWithPayloadCallback callback) = 0;

    Return<void> interfaceChain(interfaceChain_cb callback) override;
    Return<void> debug(const hidl_handle&, const hidl_vec<hidl_string>&) override;
    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override;
    Return<void> getHashChain(getHashChain_cb callback) override;
    Return<void> setHALInstrumentation() override;
    Return<bool> linkToDeath(
        const sp<::android::hardware::hidl_death_recipient>&,
        uint64_t) override;
    Return<void> ping() override;
    Return<void> getDebugInfo(getDebugInfo_cb callback) override;
    Return<void> notifySyspropsChanged() override;
    Return<bool> unlinkToDeath(
        const sp<::android::hardware::hidl_death_recipient>&) override;

    static sp<IDeviceCert> getService(const std::string& name, bool get_stub);
    static sp<IDeviceCert> tryGetService(const std::string& name, bool get_stub);
    ::android::status_t registerAsService(const std::string& name);
};
}  // namespace vendor::oculus::hardware::devicecert::V1_0
