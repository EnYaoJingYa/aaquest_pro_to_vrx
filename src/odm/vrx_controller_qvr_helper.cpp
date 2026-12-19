#include "vrx_controller_qvr_protocol.h"

#include "vrx_controller_head_alignment.h"
#include "vrx_qvr_head.h"

#include <android/hidl/base/1.0/BnHwBase.h>
#include <android/hidl/base/1.0/IBase.h>
#include <android/hidl/manager/1.0/IServiceManager.h>
#include <android/log.h>
#include <atomic>
#include <cerrno>
#include <charconv>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <dlfcn.h>
#include <hidl/HidlSupport.h>
#include <hidl/HidlTransportSupport.h>
#include <hidl/ServiceManagement.h>
#include <hidl/Static.h>
#include <hidl/Status.h>
#include <hwbinder/IPCThreadState.h>
#include <hwbinder/Parcel.h>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <time.h>
#include <unistd.h>

namespace {

constexpr char kTag[] = "VrxControllerQvrHead";
constexpr char kQvrLibrary[] = "/vendor/lib64/libqvrservice_client.qti.so";
constexpr char kDescriptor[] = "vendor.vrx.controller@1.0::IHeadProvider";
constexpr uint64_t kRetryDelayNs = 1'000'000'000ULL;
constexpr uint64_t kOffsetRefreshNs = 1'000'000'000ULL;
constexpr uint64_t kMaxCaptureAgeNs = 100'000'000ULL;
constexpr uint64_t kFutureCaptureToleranceNs = 5'000'000ULL;
constexpr uint64_t kClockCheckSlackNs = 10'000'000ULL;

bool ShouldLog(uint64_t count) {
    return count <= 3 || count % 600 == 0;
}

using android::hardware::Return;
using android::hardware::Status;
using android::hardware::Void;
using android::hardware::hidl_array;
using android::hardware::hidl_handle;
using android::hardware::hidl_string;
using android::hardware::hidl_vec;
using android::hardware::writeToParcel;
using android::hardware::IBinder;
using android::hidl::base::V1_0::BnHwBase;
using android::hidl::base::V1_0::DebugInfo;
using android::hidl::base::V1_0::IBase;

constexpr vrx::HeadCalibration3D kFactoryHeadCalibration{
    {0.16471373014901053f, 0.661211071826432f, -0.604634287670079f},
    {0.0661922773399565f, 0.013267666905486f, 0.035291296866103494f},
    0.7f,
};

uint64_t NowNs() {
    timespec value{};
    return clock_gettime(CLOCK_MONOTONIC, &value) ? 0
        : uint64_t(value.tv_sec) * 1'000'000'000ULL + value.tv_nsec;
}

struct QvrFunctions {
    void* (*create)();
    void (*release)(void*);
    void (*status_callback)();
    int (*get_vr_mode)(void*);
    int (*start_vr_mode)(void*);
    int (*stop_vr_mode)(void*);
    int (*get_tracking_mode)(void*, uint32_t*, uint32_t*);
    int (*set_tracking_mode)(void*, uint32_t);
    void (*reserved[2])();
    int (*get_param)(void*, const char*, uint32_t*, char*);
    void (*reserved2[2])();
    vrx::ReadQvrHead read_head;
};

struct QvrApi {
    uint32_t version;
    const QvrFunctions* functions;
};

static_assert(offsetof(QvrApi, functions) == 8);
static_assert(offsetof(QvrFunctions, get_param) == 0x50);
static_assert(offsetof(QvrFunctions, read_head) == 0x68);

int TrackerOffset(const QvrFunctions& functions, void* client, int64_t& output) {
    char values[2][96]{};
    const uint64_t begin = NowNs();
    uint64_t end = 0;
    for (int i = 0; i < 2; ++i) {
        uint32_t length = sizeof(values[i]);
        const char* name = i ? "tracker-android-offset-ns" : "tracker-current-time-ns";
        if (!begin || functions.get_param(client, name, &length, values[i]))
            return -ENODATA;
        if (!i) end = NowNs();
    }
    int64_t parsed[2]{};
    for (int i = 0; i < 2; ++i) {
        const size_t length = strnlen(values[i], sizeof(values[i]));
        if (length == sizeof(values[i])) return -EPROTO;
        const auto parsed_value =
            std::from_chars(values[i], values[i] + length, parsed[i]);
        if (parsed_value.ec != std::errc{} ||
                parsed_value.ptr != values[i] + length)
            return -EPROTO;
    }
    const auto mapped = vrx::QvrTimestampToMonotonic(parsed[0], parsed[1]);
    if (parsed[0] <= 0 || !mapped || !end)
        return -ESTALE;
    if ((*mapped < begin && begin - *mapped > kClockCheckSlackNs) ||
            (*mapped > end && *mapped - end > kClockCheckSlackNs))
        return -ESTALE;
    output = parsed[1];
    return 0;
}

class QvrHead {
public:
    ~QvrHead() { Stop(); }

    bool Ready() const { return functions_ && client_; }
    int VrMode() const { return Ready() ? functions_->get_vr_mode(client_) : -1; }

    int Start() {
        if (Ready()) return 0;
        Stop();
        library_ = dlopen(kQvrLibrary, RTLD_NOW | RTLD_LOCAL);
        if (!library_) return -ENOENT;
        const auto get = reinterpret_cast<const QvrApi* (*)()>(
            dlsym(library_, "getQvrServiceClientInstance"));
        const QvrApi* api = get ? get() : nullptr;
        if (!api || api->version != 8 || !api->functions) {
            Stop();
            return -EPROTO;
        }
        functions_ = api->functions;
        if (!functions_->create || !functions_->release ||
                !functions_->get_vr_mode || !functions_->get_param ||
                !functions_->start_vr_mode || !functions_->get_tracking_mode ||
                !functions_->set_tracking_mode || !functions_->read_head) {
            Stop();
            return -ENOSYS;
        }
        client_ = functions_->create();
        if (!client_) {
            Stop();
            return -ENOMEM;
        }
        __android_log_print(ANDROID_LOG_INFO, kTag, "QVR head helper ready");
        return 0;
    }

    // Quest has no native VRX runtime that starts QVR. The controller
    // backend only attaches its stereo cameras while QVR is in VRMODE_STARTED.
    int EnsureVrMode() {
        constexpr int kStopped = 4;
        constexpr int kStarted = 2;
        constexpr uint32_t kPositional = 2;
        const int initial = functions_->get_vr_mode(client_);
        uint32_t current = 0;
        uint32_t supported = 0;
        const int query = functions_->get_tracking_mode(client_, &current, &supported);
        if (initial != kStarted && initial != kStopped) return -EAGAIN;
        if (query || !(supported & kPositional)) return -ENOTSUP;
        if (current != kPositional) {
            const int selected = functions_->set_tracking_mode(client_, kPositional);
            if (selected) return -EIO;
        }
        if (initial == kStarted) return 0;
        const int started = functions_->start_vr_mode(client_);
        if (started) return -EIO;
        for (unsigned attempt = 0; attempt < 40; ++attempt) {
            if (functions_->get_vr_mode(client_) == kStarted) {
                __android_log_print(ANDROID_LOG_INFO, kTag,
                    "QVR VR mode started tracking=%u supported=0x%x",
                    kPositional, static_cast<unsigned>(supported));
                return 0;
            }
            usleep(50'000);
        }
        return -ETIMEDOUT;
    }

    void Stop() {
        if (client_ && functions_ && functions_->release)
            functions_->release(client_);
        client_ = nullptr;
        if (library_) dlclose(library_);
        library_ = nullptr;
        functions_ = nullptr;
        offset_checked_ns_ = 0;
        tracker_offset_ns_ = 0;
        mode_retry_after_ns_ = 0;
        last_mode_failure_ns_ = 0;
        previous_valid_ = current_valid_ = false;
        previous_qvr_ns_ = current_qvr_ns_ = 0;
        valid_samples_ = 0;
        offset_failures_ = 0;
        read_failures_ = 0;
        capture_rejections_ = 0;
        quality_rejections_ = 0;
        calibration_rejections_ = 0;
        target_behind_ = 0;
        predict_rejections_ = 0;
        target_ahead_ = 0;
    }

    int Sample(uint64_t target_ns, vrx::qvr::SampleResponse& output) {
        const uint32_t request_sequence = output.sequence;
        output = {};
        output.sequence = request_sequence;
        output.target_ns = static_cast<int64_t>(target_ns);
        if (!Ready()) return -ENOTCONN;
        if (functions_->get_vr_mode(client_) != 2) {
            const uint64_t mode_now = NowNs();
            if (!mode_now || mode_now < mode_retry_after_ns_) return -ENODATA;
            mode_retry_after_ns_ = mode_now + kRetryDelayNs;
            const int started = EnsureVrMode();
            if (started) {
                if (!last_mode_failure_ns_ ||
                        mode_now - last_mode_failure_ns_ >= 5'000'000'000ULL) {
                    __android_log_print(ANDROID_LOG_WARN, kTag,
                                        "QVR VR mode start failed result=%d", started);
                    last_mode_failure_ns_ = mode_now;
                }
                return -ENODATA;
            }
        }
        const uint64_t now = NowNs();
        if (!now) return -ESTALE;
        if (!offset_checked_ns_ || now - offset_checked_ns_ >= kOffsetRefreshNs) {
            int64_t offset = 0;
            const int offset_result = TrackerOffset(*functions_, client_, offset);
            if (offset_result == 0) {
                tracker_offset_ns_ = offset;
                offset_checked_ns_ = now;
            } else if (!offset_checked_ns_) {
                const uint64_t count = ++offset_failures_;
                if (ShouldLog(count))
                    __android_log_print(ANDROID_LOG_WARN, kTag,
                                        "head offset unavailable result=%d count=%llu now=%llu",
                                        offset_result, (unsigned long long)count,
                                        (unsigned long long)now);
                return -ESTALE;
            }
        }

        vrx::QvrHeadSample sample{};
        const int read = vrx::ReadQvrHeadSnapshot(
            functions_->read_head, static_cast<vrx::QvrClient*>(client_), sample);
        if (read) {
            const uint64_t count = ++read_failures_;
            if (ShouldLog(count))
                __android_log_print(ANDROID_LOG_WARN, kTag,
                                    "head snapshot failed result=%d count=%llu",
                                    read, (unsigned long long)count);
            return read;
        }
        if (sample.timestamp != current_qvr_ns_) {
            const auto captured =
                vrx::QvrTimestampToMonotonic(sample.timestamp, tracker_offset_ns_);
            const uint64_t now_after = NowNs();
            const bool future = captured && now_after && *captured > now_after &&
                *captured - now_after > kFutureCaptureToleranceNs;
            const bool stale = captured && now_after > *captured &&
                now_after - *captured > kMaxCaptureAgeNs;
            if (!captured || !now_after || future || stale) {
                const uint64_t count = ++capture_rejections_;
                if (ShouldLog(count)) {
                    const long long captured_signed = captured
                        ? static_cast<long long>(*captured) : -1;
                    const double age_ms = captured && now_after
                        ? (now_after >= *captured
                            ? double(now_after - *captured) / 1e6
                            : -double(*captured - now_after) / 1e6)
                        : 0.0;
                    __android_log_print(
                        ANDROID_LOG_WARN, kTag,
                        "head capture reject count=%llu sample_ts=%llu captured=%lld "
                        "now=%llu age_ms=%.2f future=%d max_age_ms=%.0f",
                        (unsigned long long)count,
                        (unsigned long long)sample.timestamp,
                        captured_signed,
                        (unsigned long long)now_after,
                        age_ms, future ? 1 : 0,
                        double(kMaxCaptureAgeNs) / 1e6);
                }
                return -ESTALE;
            }
            if (!std::isfinite(sample.quality) ||
                    sample.quality <= 0.0f || sample.quality > 1.0f) {
                const uint64_t count = ++quality_rejections_;
                if (ShouldLog(count))
                    __android_log_print(ANDROID_LOG_WARN, kTag,
                                        "head quality reject count=%llu quality=%.3f state=0x%x",
                                        (unsigned long long)count,
                                        double(sample.quality),
                                        static_cast<unsigned>(sample.tracking_state));
                return -EPROTO;
            }
            vrx::HeadPose3D calibrated{};
            const int result =
                vrx::CalibrateQvrHeadPose(sample, kFactoryHeadCalibration, calibrated);
            if (result) {
                const uint64_t count = ++calibration_rejections_;
                if (ShouldLog(count))
                    __android_log_print(ANDROID_LOG_WARN, kTag,
                                        "head calibration reject count=%llu result=%d quality=%.3f state=0x%x",
                                        (unsigned long long)count, result,
                                        double(sample.quality),
                                        static_cast<unsigned>(sample.tracking_state));
                return result;
            }
            previous_ = current_;
            previous_ns_ = current_ns_;
            previous_qvr_ns_ = current_qvr_ns_;
            previous_valid_ = current_valid_;
            current_ = calibrated;
            current_ns_ = *captured;
            current_qvr_ns_ = sample.timestamp;
            current_quality_ = sample.quality;
            current_state_ = sample.tracking_state;
            current_valid_ = true;
        }
        if (!current_valid_) return -ENODATA;

        vrx::HeadPose3D predicted{};
        const char* mode = "current";
        if (target_ns < current_ns_) {
            if (previous_valid_ && target_ns >= previous_ns_) {
                const int result = vrx::InterpolateHeadPose(
                    previous_, previous_ns_, current_, current_ns_,
                    target_ns, predicted);
                if (result) {
                    const uint64_t count = ++predict_rejections_;
                    if (ShouldLog(count))
                        __android_log_print(ANDROID_LOG_WARN, kTag,
                                            "head interpolate reject count=%llu result=%d "
                                            "target=%llu previous=%llu current=%llu",
                                            (unsigned long long)count, result,
                                            (unsigned long long)target_ns,
                                            (unsigned long long)previous_ns_,
                                            (unsigned long long)current_ns_);
                    return result;
                }
                output.captured_ns = static_cast<int64_t>(previous_ns_);
                mode = "interp";
            } else {
                const uint64_t count = ++target_behind_;
                if (ShouldLog(count))
                    __android_log_print(ANDROID_LOG_WARN, kTag,
                                        "head target behind count=%llu target=%llu "
                                        "current=%llu behind_ms=%.2f prev_valid=%d",
                                        (unsigned long long)count,
                                        (unsigned long long)target_ns,
                                        (unsigned long long)current_ns_,
                                        double(current_ns_ - target_ns) / 1e6,
                                        previous_valid_ ? 1 : 0);
                return -ESTALE;
            }
        } else {
            const uint64_t ahead = target_ns - current_ns_;
            if (previous_valid_ && ahead <= vrx::qvr::kMaxPredictionNs) {
                const int result = vrx::PredictHeadPose(
                    previous_, previous_ns_, current_, current_ns_, target_ns, predicted);
                if (result) {
                    const uint64_t count = ++predict_rejections_;
                    if (ShouldLog(count))
                        __android_log_print(ANDROID_LOG_WARN, kTag,
                                            "head predict reject count=%llu result=%d "
                                            "target=%llu current=%llu ahead_ms=%.2f",
                                            (unsigned long long)count, result,
                                            (unsigned long long)target_ns,
                                            (unsigned long long)current_ns_,
                                            double(ahead) / 1e6);
                    return result;
                }
                output.captured_ns = static_cast<int64_t>(current_ns_);
                mode = "predict";
            } else if (ahead <= vrx::qvr::kCurrentToleranceNs) {
                predicted = current_;
                output.captured_ns = static_cast<int64_t>(current_ns_);
                mode = "current";
            } else {
                const uint64_t count = ++target_ahead_;
                if (ShouldLog(count))
                    __android_log_print(
                        ANDROID_LOG_WARN, kTag,
                        "head target ahead count=%llu target=%llu current=%llu "
                        "ahead_ms=%.2f max_ms=%.0f prev_valid=%d",
                        (unsigned long long)count,
                        (unsigned long long)target_ns,
                        (unsigned long long)current_ns_,
                        double(ahead) / 1e6,
                        double(vrx::qvr::kMaxPredictionNs) / 1e6,
                        previous_valid_ ? 1 : 0);
                return -ESTALE;
            }
        }
        output.rotation = predicted.rotation;
        output.position = predicted.position;
        output.quality = current_quality_;
        output.tracking_state = current_state_;
        const uint64_t count = ++valid_samples_;
        if (ShouldLog(count)) {
            const double anchor_delta_ms =
                (double(static_cast<int64_t>(target_ns)) -
                 double(output.captured_ns)) / 1e6;
            __android_log_print(
                ANDROID_LOG_INFO, kTag,
                "head sample ok count=%llu mode=%s target=%llu captured=%lld "
                "anchor_delta_ms=%.2f quality=%.3f",
                (unsigned long long)count, mode,
                (unsigned long long)target_ns,
                static_cast<long long>(output.captured_ns),
                anchor_delta_ms, double(current_quality_));
        }
        return 0;
    }

private:
    void* library_ = nullptr;
    const QvrFunctions* functions_ = nullptr;
    void* client_ = nullptr;
    int64_t tracker_offset_ns_ = 0;
    uint64_t offset_checked_ns_ = 0;
    uint64_t mode_retry_after_ns_ = 0;
    uint64_t last_mode_failure_ns_ = 0;
    bool previous_valid_ = false;
    bool current_valid_ = false;
    vrx::HeadPose3D previous_{};
    vrx::HeadPose3D current_{};
    uint64_t previous_ns_ = 0;
    uint64_t current_ns_ = 0;
    uint64_t previous_qvr_ns_ = 0;
    uint64_t current_qvr_ns_ = 0;
    float current_quality_ = 0;
    uint32_t current_state_ = 0;
    uint64_t valid_samples_ = 0;
    uint64_t offset_failures_ = 0;
    uint64_t read_failures_ = 0;
    uint64_t capture_rejections_ = 0;
    uint64_t quality_rejections_ = 0;
    uint64_t calibration_rejections_ = 0;
    uint64_t target_behind_ = 0;
    uint64_t predict_rejections_ = 0;
    uint64_t target_ahead_ = 0;
};

class Description final : public IBase {
public:
    Return<void> interfaceChain(interfaceChain_cb callback) override {
        hidl_vec<hidl_string> chain{kDescriptor, IBase::descriptor};
        callback(chain);
        return Void();
    }

    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override {
        callback(kDescriptor);
        return Void();
    }

    Return<void> getHashChain(getHashChain_cb callback) override {
        hidl_vec<hidl_array<uint8_t, 32>> hashes(1);
        callback(hashes);
        return Void();
    }

    Return<void> debug(const hidl_handle&, const hidl_vec<hidl_string>&) override {
        return Void();
    }

    Return<void> setHALInstrumentation() override { return Void(); }

    Return<bool> linkToDeath(
        const android::sp<android::hardware::hidl_death_recipient>&,
        uint64_t) override {
        return false;
    }

    Return<void> ping() override { return Void(); }

    Return<void> getDebugInfo(getDebugInfo_cb callback) override {
        DebugInfo info{};
        callback(info);
        return Void();
    }

    Return<void> notifySyspropsChanged() override { return Void(); }

    Return<bool> unlinkToDeath(
        const android::sp<android::hardware::hidl_death_recipient>&) override {
        return true;
    }
};

class HeadProvider final : public IBase, public BnHwBase {
public:
    explicit HeadProvider(QvrHead& head)
        : BnHwBase(android::sp<IBase>(new Description())), head_(head) {}
    using BnHwBase::linkToDeath;
    using BnHwBase::unlinkToDeath;

    Return<void> interfaceChain(interfaceChain_cb callback) override {
        return BnHwBase::getImpl()->interfaceChain(callback);
    }

    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override {
        return BnHwBase::getImpl()->interfaceDescriptor(callback);
    }

    Return<void> getHashChain(getHashChain_cb callback) override {
        return BnHwBase::getImpl()->getHashChain(callback);
    }

    Return<void> debug(const hidl_handle& handle,
                       const hidl_vec<hidl_string>& options) override {
        return BnHwBase::getImpl()->debug(handle, options);
    }

    Return<void> setHALInstrumentation() override {
        return BnHwBase::getImpl()->setHALInstrumentation();
    }

    Return<bool> linkToDeath(
        const android::sp<android::hardware::hidl_death_recipient>& recipient,
        uint64_t cookie) override {
        return BnHwBase::getImpl()->linkToDeath(recipient, cookie);
    }

    Return<void> ping() override { return BnHwBase::getImpl()->ping(); }

    Return<void> getDebugInfo(getDebugInfo_cb callback) override {
        return BnHwBase::getImpl()->getDebugInfo(callback);
    }

    Return<void> notifySyspropsChanged() override {
        return BnHwBase::getImpl()->notifySyspropsChanged();
    }

    Return<bool> unlinkToDeath(
        const android::sp<android::hardware::hidl_death_recipient>& recipient) override {
        return BnHwBase::getImpl()->unlinkToDeath(recipient);
    }

    // Keep the QVR client alive and in VRMODE_STARTED even when no Quest
    // consumer is sampling the head pose. The Lenovo controller backend only
    // attaches its tracking cameras and accepts SCTRL frames in that mode.
    void KeepVrMode() {
        std::lock_guard lock(mutex_);
        const uint64_t now = NowNs();
        if (!head_.Ready()) {
            if (!now || now < next_start_ns_) return;
            next_start_ns_ = now + kRetryDelayNs;
            const int started = head_.Start();
            if (started &&
                    (!last_log_ns_ || now - last_log_ns_ >= 5'000'000'000ULL)) {
                __android_log_print(ANDROID_LOG_WARN, kTag,
                                    "QVR head helper watchdog start result=%d", started);
                last_log_ns_ = now;
            }
            return;
        }
        if (head_.VrMode() == 2) return;
        if (!now || now < vr_mode_retry_ns_) return;
        vr_mode_retry_ns_ = now + 500'000'000ULL;
        const int started = head_.EnsureVrMode();
        if (started &&
                (!last_log_ns_ || now - last_log_ns_ >= 5'000'000'000ULL)) {
            __android_log_print(ANDROID_LOG_WARN, kTag,
                                "QVR VR mode watchdog failed result=%d", started);
            last_log_ns_ = now;
        }
    }

    android::status_t onTransact(
        uint32_t code,
        const android::hardware::Parcel& request,
        android::hardware::Parcel* reply,
        uint32_t flags,
        TransactCallback callback) override {
        if (code >= 0x0f000000)
            return BnHwBase::onTransact(code, request, reply, flags, callback);
        if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY))
            return android::BAD_TYPE;
        if (!request.enforceInterface(kDescriptor))
            return android::PERMISSION_DENIED;
        if (code != vrx::qvr::kSampleTransaction)
            return android::UNKNOWN_TRANSACTION;

        std::array<uint8_t, vrx::qvr::kRequestBytes> raw_request{};
        if (request.read(raw_request.data(), raw_request.size()) != android::OK ||
                request.dataAvail())
            return android::BAD_VALUE;
        vrx::qvr::SampleRequest input{};
        if (vrx::qvr::Parse(raw_request, input))
            return android::BAD_VALUE;

        vrx::qvr::SampleResponse output{};
        output.sequence = input.sequence;
        output.target_ns = input.target_ns;
        output.status = Sample(static_cast<uint64_t>(input.target_ns), output);
        const auto raw_response = vrx::qvr::Encode(output);
        auto result = writeToParcel(Status::ok(), reply);
        if (!result)
            result = reply->write(raw_response.data(), raw_response.size());
        if (!result) callback(*reply);
        return result;
    }

private:
    int Sample(uint64_t target_ns, vrx::qvr::SampleResponse& response) {
        std::lock_guard lock(mutex_);
        const uint64_t now = NowNs();
        if (!head_.Ready() && now >= next_start_ns_) {
            const int started = head_.Start();
            if (started &&
                    (!last_log_ns_ || now - last_log_ns_ >= 5'000'000'000ULL)) {
                __android_log_print(ANDROID_LOG_WARN, kTag,
                                    "QVR head helper start result=%d", started);
                last_log_ns_ = now;
            }
            next_start_ns_ = now + kRetryDelayNs;
        }
        return head_.Ready() ? head_.Sample(target_ns, response) : -ENOTCONN;
    }

    QvrHead& head_;
    std::mutex mutex_;
    uint64_t next_start_ns_ = 0;
    uint64_t last_log_ns_ = 0;
    uint64_t vr_mode_retry_ns_ = 0;
};

}  // namespace

int main() {
    android::hardware::configureRpcThreadpool(2, true);
    QvrHead head;
    const int started = head.Start();
    if (!started) {
        const int mode = head.EnsureVrMode();
        if (mode) {
            __android_log_print(ANDROID_LOG_WARN, kTag,
                                "initial QVR VR mode start result=%d", mode);
        }
    } else {
        __android_log_print(ANDROID_LOG_WARN, kTag,
                            "initial QVR head start result=%d", started);
    }
    android::sp<HeadProvider> implementation = new HeadProvider(head);
    android::sp<IBase> service = implementation;
    android::sp<IBinder> binder = implementation;
    android::hardware::details::getBnConstructorMap().set(
        std::string(kDescriptor),
        [binder](void*) -> android::sp<IBinder> { return binder; });
    android::sp<android::hidl::manager::V1_0::IServiceManager> manager =
        android::hardware::defaultServiceManager();
    if (manager == nullptr) {
        __android_log_print(ANDROID_LOG_ERROR, kTag,
                            "hwservicemanager unavailable");
        return 1;
    }
    auto registration = manager->add("default", service);
    if (!registration.isOk() || !bool(registration)) {
        __android_log_print(ANDROID_LOG_ERROR, kTag,
                            "IHeadProvider registration failed");
        return 1;
    }
    __android_log_print(ANDROID_LOG_INFO, kTag,
                        "registered IHeadProvider/default");
    std::atomic<bool> watchdog_running{true};
    std::thread watchdog([&] {
        while (watchdog_running.load(std::memory_order_relaxed)) {
            implementation->KeepVrMode();
            usleep(200'000);
        }
    });
    android::hardware::joinRpcThreadpool();
    watchdog_running.store(false, std::memory_order_relaxed);
    watchdog.join();
    head.Stop();
    return 0;
}
