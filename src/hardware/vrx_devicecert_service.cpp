#include "vrx_devicecert_abi.h"

#include <android/binder_manager.h>
#include <android/log.h>
#include <fcntl.h>
#include <hidl/HidlTransportSupport.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/system_properties.h>
#include <unistd.h>

#include <aidl/android/hardware/security/keymint/Algorithm.h>
#include <aidl/android/hardware/security/keymint/Digest.h>
#include <aidl/android/hardware/security/keymint/KeyParameter.h>
#include <aidl/android/hardware/security/keymint/KeyPurpose.h>
#include <aidl/android/hardware/security/keymint/PaddingMode.h>
#include <aidl/android/hardware/security/keymint/SecurityLevel.h>
#include <aidl/android/hardware/security/keymint/Tag.h>
#include <aidl/android/system/keystore2/CreateOperationResponse.h>
#include <aidl/android/system/keystore2/Domain.h>
#include <aidl/android/system/keystore2/IKeystoreOperation.h>
#include <aidl/android/system/keystore2/IKeystoreSecurityLevel.h>
#include <aidl/android/system/keystore2/IKeystoreService.h>
#include <aidl/android/system/keystore2/KeyDescriptor.h>
#include <aidl/android/system/keystore2/KeyEntryResponse.h>
#include <aidl/android/system/keystore2/KeyMetadata.h>
#include <aidl/android/system/keystore2/ResponseCode.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <deque>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {
namespace dc = vendor::oculus::hardware::devicecert::V1_0;
namespace ks = aidl::android::system::keystore2;
namespace km = aidl::android::hardware::security::keymint;

constexpr char kTag[] = "VrxDeviceCert";
constexpr char kKeystoreInstance[] =
    "android.system.keystore2.IKeystoreService/default";
constexpr char kCertDirectory[] = "/persist/certificates/";
constexpr int32_t kSuccess = 0;
constexpr int32_t kFilesystemError = 1;
constexpr int32_t kInvalidCall = 2;
constexpr int32_t kInvalidParameter = 3;
constexpr int32_t kInvalidState = 4;
constexpr int32_t kUnsupportedCommand = 102;
constexpr int32_t kKeyGenerationFailed = 111;
constexpr int32_t kRsaFailure = 112;
constexpr int32_t kAlreadyProvisioned = 113;
constexpr int32_t kKeyNotFound = 116;
constexpr size_t kRsaBits = 2048;
constexpr size_t kRsaBytes = kRsaBits / 8;
constexpr size_t kMaxAlias = 30;
constexpr size_t kMaxSigningBlock = 1024;
constexpr size_t kMaxCertificate = 64 * 1024;
constexpr size_t kMaxNonce = 128;
constexpr size_t kMaxNonceEntries = 512;

using Clock = std::chrono::steady_clock;

std::string Text(const dc::hidl_string& value) {
    return std::string(value.c_str(), value.size());
}

bool IsAliasValid(std::string_view alias) {
    if (alias.empty() || alias.size() > kMaxAlias) return false;
    for (const unsigned char c : alias) {
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
              (c >= 'A' && c <= 'Z') || c == '_')) {
            return false;
        }
    }
    return true;
}

bool IsDomainValid(std::string_view domain) {
    if (domain.empty() || domain.size() > 64) return false;
    for (const unsigned char c : domain) {
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
              (c >= 'A' && c <= 'Z') || c == '_')) {
            return false;
        }
    }
    return true;
}

bool DeviceLocked() {
    char flash_locked[PROP_VALUE_MAX] = {};
    char verified_state[PROP_VALUE_MAX] = {};
    __system_property_get("ro.boot.flash.locked", flash_locked);
    __system_property_get("ro.boot.verifiedbootstate", verified_state);
    return std::strcmp(flash_locked, "1") == 0 &&
           std::strcmp(verified_state, "green") == 0;
}

enum class KeyState { kSecure, kInsecure };

bool ResolveState(const std::string& requested, KeyState* state) {
    if (requested == "CURRENT") {
        *state = DeviceLocked() ? KeyState::kSecure : KeyState::kInsecure;
        return true;
    }
    if (requested == "SECURE") {
        *state = KeyState::kSecure;
        return true;
    }
    if (requested == "INSECURE") {
        *state = KeyState::kInsecure;
        return true;
    }
    return false;
}

const char* StateName(KeyState state) {
    return state == KeyState::kSecure ? "secure" : "insecure";
}

std::string KeystoreAlias(const std::string& alias, KeyState state) {
    return "vrx_devicecert_" + std::string(StateName(state)) + "_" + alias;
}

std::string CertificatePath(const std::string& alias, KeyState state) {
    return std::string(kCertDirectory) + alias + "." + StateName(state) + ".crt";
}

ks::KeyDescriptor Descriptor(const std::string& alias, KeyState state) {
    ks::KeyDescriptor descriptor;
    descriptor.domain = ks::Domain::APP;
    descriptor.nspace = static_cast<int64_t>(getuid());
    descriptor.alias = KeystoreAlias(alias, state);
    return descriptor;
}

std::string StatusText(const ndk::ScopedAStatus& status) {
    if (status.isOk()) return "ok";
    std::string text = status.getDescription();
    if (status.getExceptionCode() == EX_SERVICE_SPECIFIC) {
        text += " (";
        text += ks::toString(
            static_cast<ks::ResponseCode>(status.getServiceSpecificError()));
        text += ")";
    }
    return text;
}

bool IsKeyNotFound(const ndk::ScopedAStatus& status) {
    return status.getExceptionCode() == EX_SERVICE_SPECIFIC &&
           status.getServiceSpecificError() ==
               static_cast<int32_t>(ks::ResponseCode::KEY_NOT_FOUND);
}

void Log(int priority, const std::string& message,
         const std::string& detail = {}) {
    if (detail.empty()) {
        __android_log_print(priority, kTag, "%s", message.c_str());
    } else {
        __android_log_print(priority, kTag, "%s: %s", message.c_str(),
                            detail.c_str());
    }
}

dc::hidl_vec<uint8_t> ToHidlVector(const std::vector<uint8_t>& input) {
    dc::hidl_vec<uint8_t> output;
    output.resize(input.size());
    if (!input.empty()) {
        std::memcpy(output.data(), input.data(), input.size());
    }
    return output;
}

class KeystoreBackend {
public:
    bool KeyExists(const ks::KeyDescriptor& descriptor, bool* exists,
                   std::string* error) {
        *exists = false;
        ks::KeyMetadata metadata;
        bool missing = false;
        if (!LoadMetadata(descriptor, &metadata, &missing, error)) return false;
        *exists = !missing;
        return true;
    }

    int32_t GenerateKey(const ks::KeyDescriptor& descriptor,
                        std::string* error) {
        auto level = SecurityLevel(error);
        if (!level) return kInvalidState;

        std::vector<km::KeyParameter> params;
        Add(params, km::Tag::PURPOSE, km::KeyPurpose::SIGN);
        Add(params, km::Tag::PURPOSE, km::KeyPurpose::VERIFY);
        Add(params, km::Tag::ALGORITHM, km::Algorithm::RSA);
        Add(params, km::Tag::KEY_SIZE,
            km::KeyParameterValue::make<km::KeyParameterValue::integer>(
                static_cast<int32_t>(kRsaBits)));
        Add(params, km::Tag::RSA_PUBLIC_EXPONENT,
            km::KeyParameterValue::make<km::KeyParameterValue::integer>(
                65537));
        // DeviceCert signs a digest supplied by its caller. KeyMint raw-RSA mode
        // lets this HAL apply the exact RFC 8017 DigestInfo and PKCS#1 v1.5
        // block without hashing the digest a second time.
        Add(params, km::Tag::DIGEST, km::Digest::NONE);
        Add(params, km::Tag::PADDING, km::PaddingMode::NONE);

        ks::KeyMetadata metadata;
        auto status = level->generateKey(descriptor, std::nullopt, params, 0,
                                         std::vector<uint8_t>{}, &metadata);
        if (!status.isOk()) {
            *error = "Keystore2 generateKey failed: " + StatusText(status);
            return kKeyGenerationFailed;
        }
        if (!metadata.certificate || metadata.certificate->empty()) {
            *error = "Keystore2 returned no hardware key certificate";
            std::string ignored;
            DeleteKey(descriptor, &ignored);
            return kKeyGenerationFailed;
        }
        std::vector<uint8_t> spki;
        if (!ExtractSpki(*metadata.certificate, &spki, error)) {
            DeleteKey(descriptor, error);
            return kKeyGenerationFailed;
        }
        return kSuccess;
    }

    int32_t GetPublicKey(const ks::KeyDescriptor& descriptor,
                         std::vector<uint8_t>* public_key,
                         std::string* error) {
        public_key->clear();
        ks::KeyMetadata metadata;
        bool missing = false;
        if (!LoadMetadata(descriptor, &metadata, &missing, error)) {
            return kInvalidState;
        }
        if (missing) return kKeyNotFound;
        if (!metadata.certificate || metadata.certificate->empty()) {
            *error = "Keystore2 key has no certificate public key";
            return kInvalidState;
        }
        if (!ExtractSpki(*metadata.certificate, public_key, error)) {
            return kInvalidState;
        }
        return kSuccess;
    }

    int32_t Sign(const ks::KeyDescriptor& descriptor,
                 const std::vector<uint8_t>& digest,
                 const std::string& algorithm,
                 std::vector<uint8_t>* signature, std::string* error) {
        signature->clear();
        DigestInfo info;
        if (!SelectDigest(algorithm, digest.size(), &info)) {
            *error = "unsupported signature algorithm or digest length";
            return kInvalidParameter;
        }

        std::vector<uint8_t> block(kRsaBytes, 0xff);
        const size_t t_length = info.prefix.size() + digest.size();
        if (t_length + 11 > block.size()) {
            *error = "digest does not fit RSA-2048 PKCS#1 v1.5 block";
            return kInvalidParameter;
        }
        block[0] = 0x00;
        block[1] = 0x01;
        const size_t separator = block.size() - t_length - 1;
        block[separator] = 0x00;
        std::copy(info.prefix.begin(), info.prefix.end(),
                  block.begin() + separator + 1);
        std::copy(digest.begin(), digest.end(),
                  block.begin() + separator + 1 + info.prefix.size());

        auto level = SecurityLevel(error);
        if (!level) return kInvalidState;

        std::vector<km::KeyParameter> params;
        Add(params, km::Tag::PURPOSE, km::KeyPurpose::SIGN);
        Add(params, km::Tag::ALGORITHM, km::Algorithm::RSA);
        Add(params, km::Tag::DIGEST, km::Digest::NONE);
        Add(params, km::Tag::PADDING, km::PaddingMode::NONE);

        ks::CreateOperationResponse response;
        auto status = level->createOperation(descriptor, params, false, &response);
        if (!status.isOk()) {
            *error = "Keystore2 createOperation failed: " + StatusText(status);
            return IsKeyNotFound(status) ? kKeyNotFound : kRsaFailure;
        }
        if (!response.iOperation || response.operationChallenge) {
            Abort(response.iOperation);
            *error = "Keystore2 returned an invalid or authorization-gated operation";
            return kInvalidState;
        }

        std::optional<std::vector<uint8_t>> ignored;
        status = response.iOperation->update(block, &ignored);
        if (!status.isOk()) {
            *error = "Keystore2 RSA update failed: " + StatusText(status);
            Abort(response.iOperation);
            return kRsaFailure;
        }
        std::optional<std::vector<uint8_t>> output;
        status = response.iOperation->finish(std::nullopt, std::nullopt, &output);
        if (!status.isOk()) {
            *error = "Keystore2 RSA finish failed: " + StatusText(status);
            return IsKeyNotFound(status) ? kKeyNotFound : kRsaFailure;
        }
        if (!output || output->empty()) {
            *error = "Keystore2 returned an empty RSA signature";
            return kRsaFailure;
        }
        *signature = std::move(*output);
        return kSuccess;
    }

    bool DeleteKey(const ks::KeyDescriptor& descriptor, std::string* error) {
        auto service = Keystore();
        if (!service) {
            *error = "Keystore2 service is unavailable";
            return false;
        }
        auto status = service->deleteKey(descriptor);
        if (status.isOk() || IsKeyNotFound(status)) return true;
        *error = "Keystore2 deleteKey failed: " + StatusText(status);
        return false;
    }

    static bool CertificateSpki(const std::vector<uint8_t>& certificate,
                                std::vector<uint8_t>* spki,
                                std::string* error) {
        return ExtractSpki(certificate, spki, error);
    }

private:
    struct DigestInfo {
        std::array<uint8_t, 19> prefix{};
    };

    static void Add(std::vector<km::KeyParameter>& params, km::Tag tag,
                    const km::KeyParameterValue& value) {
        km::KeyParameter parameter;
        parameter.tag = tag;
        parameter.value = value;
        params.push_back(std::move(parameter));
    }

    static bool SelectDigest(const std::string& algorithm, size_t length,
                             DigestInfo* info) {
        static constexpr std::array<uint8_t, 19> kSha256{
            0x30, 0x31, 0x30, 0x0d, 0x06, 0x09, 0x60, 0x86, 0x48, 0x01,
            0x65, 0x03, 0x04, 0x02, 0x01, 0x05, 0x00, 0x04, 0x20};
        static constexpr std::array<uint8_t, 19> kSha384{
            0x30, 0x41, 0x30, 0x0d, 0x06, 0x09, 0x60, 0x86, 0x48, 0x01,
            0x65, 0x03, 0x04, 0x02, 0x02, 0x05, 0x00, 0x04, 0x30};
        static constexpr std::array<uint8_t, 19> kSha512{
            0x30, 0x51, 0x30, 0x0d, 0x06, 0x09, 0x60, 0x86, 0x48, 0x01,
            0x65, 0x03, 0x04, 0x02, 0x03, 0x05, 0x00, 0x04, 0x40};
        if (algorithm == "SHA256withRSA" && length == 32) {
            info->prefix = kSha256;
            return true;
        }
        if (algorithm == "SHA384withRSA" && length == 48) {
            info->prefix = kSha384;
            return true;
        }
        if (algorithm == "SHA512withRSA" && length == 64) {
            info->prefix = kSha512;
            return true;
        }
        return false;
    }

    static void Abort(const std::shared_ptr<ks::IKeystoreOperation>& operation) {
        if (operation) {
            std::string ignored;
            auto status = operation->abort();
            if (!status.isOk()) ignored = StatusText(status);
        }
    }

    std::shared_ptr<ks::IKeystoreService> Keystore() {
        std::lock_guard lock(mutex_);
        if (service_) return service_;
        AIBinder* binder = AServiceManager_checkService(kKeystoreInstance);
        if (!binder) return nullptr;
        service_ = ks::IKeystoreService::fromBinder(
            ndk::SpAIBinder(binder));
        return service_;
    }

    std::shared_ptr<ks::IKeystoreSecurityLevel> SecurityLevel(
        std::string* error) {
        auto service = Keystore();
        if (!service) {
            *error = "Keystore2 service is not registered";
            return nullptr;
        }
        std::shared_ptr<ks::IKeystoreSecurityLevel> level;
        auto status = service->getSecurityLevel(
            km::SecurityLevel::TRUSTED_ENVIRONMENT, &level);
        if (!status.isOk()) {
            *error = "Keystore2 getSecurityLevel(TRUSTED_ENVIRONMENT) failed: " +
                     StatusText(status);
            ResetService();
            return nullptr;
        }
        if (!level) {
            *error = "Keystore2 returned a null TEE security level";
            return nullptr;
        }
        return level;
    }

    bool LoadMetadata(const ks::KeyDescriptor& descriptor,
                      ks::KeyMetadata* metadata, bool* missing,
                      std::string* error) {
        *missing = false;
        auto service = Keystore();
        if (!service) {
            *error = "Keystore2 service is not registered";
            return false;
        }
        ks::KeyEntryResponse response;
        auto status = service->getKeyEntry(descriptor, &response);
        if (!status.isOk()) {
            if (IsKeyNotFound(status)) {
                *missing = true;
                return true;
            }
            *error = "Keystore2 getKeyEntry failed: " + StatusText(status);
            return false;
        }
        *metadata = std::move(response.metadata);
        return true;
    }

    void ResetService() {
        std::lock_guard lock(mutex_);
        service_.reset();
    }

    static bool ReadTlv(const std::vector<uint8_t>& data, size_t* offset,
                        uint8_t expected_tag, size_t* content_offset,
                        size_t* content_length) {
        if (*offset >= data.size()) return false;
        const uint8_t tag = data[(*offset)++];
        if (tag != expected_tag || *offset >= data.size()) return false;
        uint8_t length_byte = data[(*offset)++];
        size_t length = 0;
        if ((length_byte & 0x80) == 0) {
            length = length_byte;
        } else {
            const size_t count = length_byte & 0x7f;
            if (count == 0 || count > sizeof(size_t) || count > 4 ||
                count > data.size() - *offset) {
                return false;
            }
            for (size_t i = 0; i < count; ++i) {
                length = (length << 8) | data[(*offset)++];
            }
        }
        if (length > data.size() - *offset) return false;
        *content_offset = *offset;
        *content_length = length;
        *offset += length;
        return true;
    }

    static bool SkipTlv(const std::vector<uint8_t>& data, size_t* offset,
                        uint8_t expected_tag) {
        size_t content_offset = 0;
        size_t content_length = 0;
        return ReadTlv(data, offset, expected_tag, &content_offset,
                       &content_length);
    }

    static bool ExtractSpki(const std::vector<uint8_t>& certificate,
                            std::vector<uint8_t>* spki, std::string* error) {
        spki->clear();
        size_t offset = 0;
        size_t outer_offset = 0;
        size_t outer_length = 0;
        if (!ReadTlv(certificate, &offset, 0x30, &outer_offset, &outer_length) ||
            offset != certificate.size() || outer_length < 64) {
            *error = "certificate is not a single DER sequence";
            return false;
        }
        const size_t outer_end = outer_offset + outer_length;
        offset = outer_offset;
        size_t tbs_offset = 0;
        size_t tbs_length = 0;
        if (!ReadTlv(certificate, &offset, 0x30, &tbs_offset, &tbs_length)) {
            *error = "certificate has no tbsCertificate";
            return false;
        }
        const size_t tbs_end = tbs_offset + tbs_length;
        if (tbs_end > outer_end || offset > outer_end) {
            *error = "certificate tbsCertificate exceeds its sequence";
            return false;
        }
        offset = tbs_offset;
        if (offset < tbs_end && certificate[offset] == 0xa0) {
            if (!SkipTlv(certificate, &offset, 0xa0)) {
                *error = "invalid certificate version field";
                return false;
            }
        }
        if (!SkipTlv(certificate, &offset, 0x02) ||
            !SkipTlv(certificate, &offset, 0x30) ||
            !SkipTlv(certificate, &offset, 0x30) ||
            !SkipTlv(certificate, &offset, 0x30) ||
            !SkipTlv(certificate, &offset, 0x30)) {
            *error = "certificate tbsCertificate has an invalid prefix";
            return false;
        }
        const size_t spki_start = offset;
        size_t spki_content = 0;
        size_t spki_length = 0;
        if (!ReadTlv(certificate, &offset, 0x30, &spki_content, &spki_length) ||
            offset > tbs_end || spki_content + spki_length > tbs_end ||
            spki_length < 32) {
            *error = "certificate has no valid subjectPublicKeyInfo";
            return false;
        }
        spki->assign(certificate.begin() + spki_start,
                     certificate.begin() + offset);
        return true;
    }

    std::mutex mutex_;
    std::shared_ptr<ks::IKeystoreService> service_;
};

int ReadFile(const std::string& path, std::vector<uint8_t>* data,
             std::string* error) {
    data->clear();
    int fd = open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        if (errno == ENOENT) return kKeyNotFound;
        *error = "open(" + path + ") failed: " + std::strerror(errno);
        return kFilesystemError;
    }
    struct stat info {};
    if (fstat(fd, &info) != 0 || info.st_size < 0 ||
        static_cast<size_t>(info.st_size) > kMaxCertificate) {
        *error = "invalid certificate file size: " + path;
        close(fd);
        return kFilesystemError;
    }
    data->resize(static_cast<size_t>(info.st_size));
    size_t done = 0;
    while (done < data->size()) {
        ssize_t count = read(fd, data->data() + done, data->size() - done);
        if (count > 0) {
            done += static_cast<size_t>(count);
            continue;
        }
        if (count < 0 && errno == EINTR) continue;
        *error = "read(" + path + ") failed: " + std::strerror(errno);
        close(fd);
        data->clear();
        return kFilesystemError;
    }
    close(fd);
    return kSuccess;
}

bool WriteAll(int fd, const uint8_t* data, size_t length) {
    size_t done = 0;
    while (done < length) {
        ssize_t count = write(fd, data + done, length - done);
        if (count > 0) {
            done += static_cast<size_t>(count);
            continue;
        }
        if (count < 0 && errno == EINTR) continue;
        return false;
    }
    return true;
}

int WriteFile(const std::string& path, const std::vector<uint8_t>& data,
              std::string* error) {
    if (data.empty() || data.size() > kMaxCertificate) {
        *error = "certificate size is invalid";
        return kInvalidParameter;
    }
    const std::string temporary = path + ".tmp";
    int fd = open(temporary.c_str(),
                  O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    if (fd < 0) {
        *error = "open(" + temporary + ") failed: " + std::strerror(errno);
        return kFilesystemError;
    }
    bool ok = WriteAll(fd, data.data(), data.size()) && fsync(fd) == 0;
    const int saved_errno = errno;
    if (close(fd) != 0) ok = false;
    if (!ok || rename(temporary.c_str(), path.c_str()) != 0) {
        *error = "persist certificate failed: " +
                 std::string(std::strerror(saved_errno ? saved_errno : errno));
        unlink(temporary.c_str());
        return kFilesystemError;
    }
    return kSuccess;
}

class DeviceCertService final : public dc::IDeviceCert {
public:
    dc::Return<int32_t> generateRsaKeyPair(
        const dc::hidl_string& alias) override {
        return Fail<int32_t>(alias, "legacy key generation",
                             kInvalidCall);
    }

    dc::Return<int32_t> generateRsaKeyPairForCurrentSecureState(
        const dc::hidl_string& alias_value) override {
        const std::string alias = Text(alias_value);
        if (!IsAliasValid(alias)) return kInvalidParameter;
        KeyState state;
        if (!ResolveState("CURRENT", &state)) return kInvalidState;
        auto descriptor = Descriptor(alias, state);
        bool exists = false;
        std::string error;
        if (!keystore_.KeyExists(descriptor, &exists, &error)) {
            Log(ANDROID_LOG_ERROR, "verify existing key failed", error);
            return kInvalidState;
        }
        if (exists) return kAlreadyProvisioned;
        const int32_t result = keystore_.GenerateKey(descriptor, &error);
        if (result == kSuccess) {
            Log(ANDROID_LOG_INFO,
                "generated hardware RSA key for alias=" + alias +
                    " state=" + StateName(state));
        } else {
            Log(ANDROID_LOG_ERROR, "hardware RSA key generation failed", error);
        }
        return result;
    }

    dc::Return<void> verifyKey(
        const dc::hidl_string&, VerifyKeyCallback callback) override {
        Log(ANDROID_LOG_WARN, "legacy verifyKey is not implemented");
        if (callback) callback(kInvalidCall, false);
        return {};
    }

    dc::Return<void> verifyKeyForCurrentSecureState(
        const dc::hidl_string& alias_value,
        VerifyKeyForCurrentSecureStateCallback callback) override {
        const std::string alias = Text(alias_value);
        if (!IsAliasValid(alias)) {
            if (callback) callback(kInvalidParameter, false);
            return {};
        }
        KeyState state;
        if (!ResolveState("CURRENT", &state)) {
            if (callback) callback(kInvalidState, false);
            return {};
        }
        bool exists = false;
        std::string error;
        if (!keystore_.KeyExists(Descriptor(alias, state), &exists, &error)) {
            Log(ANDROID_LOG_ERROR, "verify hardware key failed", error);
            if (callback) callback(kInvalidState, false);
            return {};
        }
        if (callback) callback(kSuccess, exists);
        return {};
    }

    dc::Return<void> getPublicKey(
        const dc::hidl_string& alias_value,
        const dc::hidl_string& state_value,
        GetPublicKeyCallback callback) override {
        const std::string alias = Text(alias_value);
        KeyState state;
        if (!IsAliasValid(alias) || !ResolveState(Text(state_value), &state)) {
            if (callback) callback(kInvalidParameter, {});
            return {};
        }
        std::vector<uint8_t> key;
        std::string error;
        const int32_t result =
            keystore_.GetPublicKey(Descriptor(alias, state), &key, &error);
        if (result == kSuccess) {
            if (callback) callback(kSuccess, ToHidlVector(key));
        } else {
            if (result != kKeyNotFound) {
                Log(ANDROID_LOG_ERROR, "getPublicKey failed", error);
            }
            if (callback) callback(result, {});
        }
        return {};
    }

    dc::Return<void> sign(
        const dc::hidl_string& alias_value,
        const dc::hidl_string& algorithm_value,
        const dc::hidl_vec<uint8_t>& digest,
        SignCallback callback) override {
        const std::string alias = Text(alias_value);
        const std::string algorithm = Text(algorithm_value);
        if (!IsAliasValid(alias) || digest.size() > kMaxSigningBlock) {
            if (callback) callback(kInvalidParameter, {});
            return {};
        }
        KeyState state;
        if (!ResolveState("CURRENT", &state)) {
            if (callback) callback(kInvalidState, {});
            return {};
        }
        std::vector<uint8_t> signature;
        std::string error;
        const int32_t result = keystore_.Sign(
            Descriptor(alias, state), std::vector<uint8_t>(digest.begin(),
                                                           digest.end()),
            algorithm, &signature, &error);
        if (result == kSuccess) {
            if (callback) callback(kSuccess, ToHidlVector(signature));
        } else {
            if (result != kKeyNotFound) {
                Log(ANDROID_LOG_ERROR, "hardware RSA sign failed", error);
            }
            if (callback) callback(result, {});
        }
        return {};
    }

    dc::Return<void> loadCertificate(
        const dc::hidl_string& alias_value,
        const dc::hidl_string& state_value,
        LoadCertificateCallback callback) override {
        const std::string alias = Text(alias_value);
        KeyState state;
        if (!IsAliasValid(alias) || !ResolveState(Text(state_value), &state)) {
            if (callback) callback(kInvalidParameter, {});
            return {};
        }
        std::vector<uint8_t> certificate;
        std::string error;
        const int32_t result =
            ReadFile(CertificatePath(alias, state), &certificate, &error);
        if (result == kSuccess) {
            if (callback) callback(kSuccess, ToHidlVector(certificate));
        } else {
            if (result != kKeyNotFound) {
                Log(ANDROID_LOG_ERROR, "loadCertificate failed", error);
            }
            if (callback) callback(result, {});
        }
        return {};
    }

    dc::Return<int32_t> storeCertificate(
        const dc::hidl_string& alias_value,
        const dc::hidl_string& state_value,
        const dc::hidl_vec<uint8_t>& certificate_value) override {
        const std::string alias = Text(alias_value);
        KeyState state;
        if (!IsAliasValid(alias) || !ResolveState(Text(state_value), &state)) {
            return kInvalidParameter;
        }
        std::vector<uint8_t> certificate(certificate_value.begin(),
                                         certificate_value.end());
        std::vector<uint8_t> certificate_spki;
        std::string error;
        if (!KeystoreBackend::CertificateSpki(certificate, &certificate_spki,
                                              &error)) {
            Log(ANDROID_LOG_ERROR, "rejecting malformed certificate", error);
            return kInvalidParameter;
        }
        std::vector<uint8_t> key_spki;
        const int32_t key_result =
            keystore_.GetPublicKey(Descriptor(alias, state), &key_spki, &error);
        if (key_result != kSuccess) {
            if (key_result != kKeyNotFound) {
                Log(ANDROID_LOG_ERROR, "cannot validate certificate key", error);
            }
            return key_result;
        }
        if (certificate_spki != key_spki) {
            Log(ANDROID_LOG_ERROR,
                "rejecting certificate whose public key differs from hardware key");
            return kInvalidParameter;
        }
        return WriteFile(CertificatePath(alias, state), certificate, &error);
    }

    dc::Return<void> getDeviceLockState(
        GetDeviceLockStateCallback callback) override {
        if (callback) callback(kSuccess, DeviceLocked());
        return {};
    }

    dc::Return<int32_t> prototypeProvision(
        const dc::hidl_string&, const dc::hidl_vec<uint8_t>&,
        const dc::hidl_vec<uint8_t>&,
        const dc::hidl_vec<uint8_t>&) override {
        Log(ANDROID_LOG_ERROR,
            "prototypeProvision rejected: no compatible VRX TEE OVRTZ transport");
        return kUnsupportedCommand;
    }

    dc::Return<int32_t> removeInsecureDeviceIdentity() override {
        constexpr char kIdentityAlias[] = "device_identity";
        std::string error;
        if (!keystore_.DeleteKey(
                Descriptor(kIdentityAlias, KeyState::kInsecure), &error)) {
            Log(ANDROID_LOG_ERROR, "delete insecure hardware key failed", error);
            return kInvalidState;
        }
        const std::string path =
            CertificatePath(kIdentityAlias, KeyState::kInsecure);
        if (unlink(path.c_str()) != 0 && errno != ENOENT) {
            Log(ANDROID_LOG_ERROR, "unlink insecure certificate failed",
                std::strerror(errno));
            return kFilesystemError;
        }
        return kSuccess;
    }

    dc::Return<void> createNonce(
        const dc::hidl_string& domain_value, int32_t ttl_seconds,
        bool one_time, int32_t length,
        CreateNonceCallback callback) override {
        const std::string domain = Text(domain_value);
        if (!IsDomainValid(domain) || ttl_seconds <= 0 ||
            ttl_seconds > 7 * 24 * 60 * 60 || length < 16 ||
            length > static_cast<int32_t>(kMaxNonce)) {
            if (callback) callback(kInvalidParameter, {});
            return {};
        }
        std::vector<uint8_t> random(static_cast<size_t>(length));
        size_t done = 0;
        while (done < random.size()) {
            ssize_t count = getrandom(random.data() + done,
                                      random.size() - done, 0);
            if (count > 0) {
                done += static_cast<size_t>(count);
                continue;
            }
            if (count < 0 && errno == EINTR) continue;
            Log(ANDROID_LOG_ERROR, "getrandom failed", std::strerror(errno));
            if (callback) callback(kFilesystemError, {});
            return {};
        }
        static constexpr char kHex[] = "0123456789abcdef";
        std::string nonce;
        nonce.resize(random.size() * 2);
        for (size_t i = 0; i < random.size(); ++i) {
            nonce[i * 2] = kHex[random[i] >> 4];
            nonce[i * 2 + 1] = kHex[random[i] & 0x0f];
        }
        {
            std::lock_guard lock(nonce_mutex_);
            PruneNoncesLocked(Clock::now());
            auto& entries = nonces_[domain];
            while (entries.size() >= 64) {
                entries.pop_front();
                --nonce_count_;
            }
            entries.push_back(
                {nonce, Clock::now() + std::chrono::seconds(ttl_seconds),
                 one_time});
            ++nonce_count_;
            while (nonce_count_ > kMaxNonceEntries) EvictOldestLocked();
        }
        dc::hidl_string reply;
        reply.setToExternal(nonce.data(), nonce.size());
        if (callback) callback(kSuccess, reply);
        return {};
    }

    dc::Return<void> verifyNonce(
        const dc::hidl_string& domain_value, const dc::hidl_string& nonce_value,
        VerifyNonceCallback callback) override {
        const std::string domain = Text(domain_value);
        const std::string nonce = Text(nonce_value);
        if (!IsDomainValid(domain) || nonce.empty()) {
            if (callback) callback(kInvalidParameter, false);
            return {};
        }
        bool valid = false;
        {
            std::lock_guard lock(nonce_mutex_);
            const auto now = Clock::now();
            PruneNoncesLocked(now);
            auto found = nonces_.find(domain);
            if (found != nonces_.end()) {
                auto& entries = found->second;
                for (auto it = entries.begin(); it != entries.end(); ++it) {
                    if (!ConstantTimeEquals(it->value, nonce)) continue;
                    valid = it->expires > now;
                    if (it->one_time) {
                        entries.erase(it);
                        --nonce_count_;
                    }
                    break;
                }
                if (entries.empty()) nonces_.erase(found);
            }
        }
        if (callback) callback(kSuccess, valid);
        return {};
    }

    dc::Return<int32_t> invalidateNonce(
        const dc::hidl_string& domain_value) override {
        const std::string domain = Text(domain_value);
        if (!IsDomainValid(domain)) return kInvalidParameter;
        std::lock_guard lock(nonce_mutex_);
        auto found = nonces_.find(domain);
        if (found != nonces_.end()) {
            nonce_count_ -= found->second.size();
            nonces_.erase(found);
        }
        return kSuccess;
    }

    dc::Return<void> ovrtzAttestPayload(
        const dc::hidl_string&, const dc::hidl_vec<uint8_t>&,
        OvrtzAttestPayloadCallback callback) override {
        UnsupportedOvrtz("ovrtzAttestPayload");
        if (callback) callback(kUnsupportedCommand, {}, {});
        return {};
    }

    dc::Return<int32_t> ovrtzHandleDeviceCheckInToken(
        const dc::hidl_vec<uint8_t>&) override {
        UnsupportedOvrtz("ovrtzHandleDeviceCheckInToken");
        return kUnsupportedCommand;
    }

    dc::Return<void> ovrtzValidateDeviceCheckInToken(
        const dc::hidl_vec<uint8_t>&,
        OvrtzValidateDeviceCheckInTokenCallback callback) override {
        UnsupportedOvrtz("ovrtzValidateDeviceCheckInToken");
        if (callback) callback(kUnsupportedCommand, false);
        return {};
    }

    dc::Return<int32_t> ovrtzKeyBoxProvision(
        const dc::hidl_vec<uint8_t>&, bool) override {
        UnsupportedOvrtz("ovrtzKeyBoxProvision");
        return kUnsupportedCommand;
    }

    dc::Return<int32_t> isKeyBoxProvisioned() override {
        UnsupportedOvrtz("isKeyBoxProvisioned");
        return kUnsupportedCommand;
    }

    dc::Return<int32_t> removeKeyBox() override {
        UnsupportedOvrtz("removeKeyBox");
        return kUnsupportedCommand;
    }

    dc::Return<void> attestSecurityInfoWithPayload(
        const dc::hidl_string&,
        AttestSecurityInfoWithPayloadCallback callback) override {
        Log(ANDROID_LOG_ERROR,
            "attestSecurityInfoWithPayload rejected: VRX has no OVRTZ TA");
        if (callback) callback(kUnsupportedCommand, {}, {});
        return {};
    }

private:
    struct NonceRecord {
        std::string value;
        Clock::time_point expires;
        bool one_time;
    };

    template <typename T>
    static dc::Return<T> Fail(const dc::hidl_string& alias,
                              const char* operation, int32_t result) {
        Log(ANDROID_LOG_WARN,
            std::string(operation) + " is unavailable for " + Text(alias));
        return result;
    }

    static void UnsupportedOvrtz(const char* method) {
        Log(ANDROID_LOG_ERROR,
            std::string(method) +
                " rejected: no Meta OVRTZ TA exists in the VRX TEE");
    }

    static bool ConstantTimeEquals(const std::string& lhs,
                                   const std::string& rhs) {
        if (lhs.size() != rhs.size()) return false;
        uint8_t difference = 0;
        for (size_t i = 0; i < lhs.size(); ++i) {
            difference |=
                static_cast<uint8_t>(lhs[i]) ^ static_cast<uint8_t>(rhs[i]);
        }
        return difference == 0;
    }

    void PruneNoncesLocked(Clock::time_point now) {
        for (auto map_it = nonces_.begin(); map_it != nonces_.end();) {
            auto& entries = map_it->second;
            const size_t before = entries.size();
            entries.erase(
                std::remove_if(entries.begin(), entries.end(),
                               [now](const NonceRecord& record) {
                                   return record.expires <= now;
                               }),
                entries.end());
            nonce_count_ -= before - entries.size();
            if (entries.empty()) {
                map_it = nonces_.erase(map_it);
            } else {
                ++map_it;
            }
        }
    }

    void EvictOldestLocked() {
        auto oldest_map = nonces_.end();
        std::deque<NonceRecord>::iterator oldest;
        bool have_oldest = false;
        for (auto map_it = nonces_.begin(); map_it != nonces_.end(); ++map_it) {
            for (auto it = map_it->second.begin(); it != map_it->second.end();
                 ++it) {
                if (!have_oldest || it->expires < oldest->expires) {
                    oldest_map = map_it;
                    oldest = it;
                    have_oldest = true;
                }
            }
        }
        if (!have_oldest) return;
        oldest_map->second.erase(oldest);
        --nonce_count_;
        if (oldest_map->second.empty()) nonces_.erase(oldest_map);
    }

    KeystoreBackend keystore_;
    std::mutex nonce_mutex_;
    std::unordered_map<std::string, std::deque<NonceRecord>> nonces_;
    size_t nonce_count_ = 0;
};
}  // namespace

int main() {
    android::hardware::configureRpcThreadpool(4, true);
    if (dc::IDeviceCert::tryGetService("default", false)) {
        Log(ANDROID_LOG_ERROR,
            "vendor.oculus.hardware.devicecert@1.0::IDeviceCert/default already registered");
        return 2;
    }
    android::sp<DeviceCertService> service = new DeviceCertService();
    const auto registered = service->registerAsService("default");
    if (registered != android::OK) {
        Log(ANDROID_LOG_ERROR,
            "IDeviceCert/default registration failed result=" +
                std::to_string(registered));
        return 3;
    }
    Log(ANDROID_LOG_INFO,
        "IDeviceCert/default registered with VRX Keystore2 hardware keys");
    android::hardware::joinRpcThreadpool();
    return 0;
}
