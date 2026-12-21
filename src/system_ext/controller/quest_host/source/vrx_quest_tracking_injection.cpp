#include "vrx_quest_tracking_injection.h"
#include "vrx_controller_heads.h"

#include <android/binder_ibinder.h>
#include <android/binder_parcel.h>
#include <android/binder_status.h>
#include <log/log.h>

#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <dlfcn.h>
#include <mutex>
#include <thread>
#include <vector>

namespace vrx {
namespace {

constexpr char kInjectionServiceName[] =
        "oculus.internal.virtual_input.ITrackingDataInjectionService/default";
constexpr char kInjectionDescriptor[] =
        "oculus.internal.virtual_input.ITrackingDataInjectionService";

void* IgnoreCreate(void*) {
    return nullptr;
}

void IgnoreDestroy(void*) {}

binder_status_t IgnoreTransact(
        AIBinder*, transaction_code_t, const AParcel*, AParcel*) {
    return STATUS_UNKNOWN_TRANSACTION;
}

struct CallResult {
    binder_status_t transact = STATUS_UNKNOWN_ERROR;
    binder_status_t header = STATUS_UNKNOWN_ERROR;
    binder_exception_t exception = EX_TRANSACTION_FAILED;
    bool accepted = false;
};

CallResult CallRemotePoseField(
        AIBinder* binder, const char* device_id, int32_t field,
        const float* values, int32_t count) {
    CallResult result;
    AParcel* request = nullptr;
    result.transact = AIBinder_prepareTransaction(binder, &request);
    if (result.transact != STATUS_OK || request == nullptr) {
        return result;
    }

    binder_status_t write = AParcel_writeString(
            request, device_id, static_cast<int32_t>(std::strlen(device_id)));
    if (write == STATUS_OK) write = AParcel_writeInt32(request, field);
    if (write == STATUS_OK) {
        write = AParcel_writeFloatArray(request, values, count);
    }
    if (write != STATUS_OK) {
        result.transact = write;
        AParcel_delete(request);
        return result;
    }

    AParcel* reply = nullptr;
    result.transact = AIBinder_transact(
            binder, /*code=*/1, &request, &reply, /*flags=*/0);
    if (result.transact != STATUS_OK || reply == nullptr) {
        return result;
    }

    AStatus* status = nullptr;
    result.header = AParcel_readStatusHeader(reply, &status);
    if (result.header == STATUS_OK && status != nullptr) {
        result.exception = AStatus_getExceptionCode(status);
        if (AStatus_isOk(status)) {
            result.header = AParcel_readBool(reply, &result.accepted);
            if (result.header != STATUS_OK) result.accepted = false;
        }
        AStatus_delete(status);
    }
    AParcel_delete(reply);
    return result;
}

void ReadFourthFloat(char* output, size_t size, const std::vector<float>& values) {
    std::snprintf(output, size, "%.4f",
                  values.size() > 3 ? values[3] : 0.0f);
}

}  // namespace

class QuestTrackingInjection::Impl {
public:
    Impl() : worker_([this] { Run(); }) {}

    ~Impl() {
        Stop();
        DropBinder();
    }

    bool Submit(unsigned hand, uint64_t address, uint64_t target_ns, const ControllerPose& pose,
                const std::array<float, 3>& linear_velocity,
                const std::array<float, 3>& angular_velocity,
                const std::array<float, 3>& linear_acceleration) {
        if (hand > 1 || !address || !ControllerTargetFresh(target_ns, MonotonicNs())) return false;
        std::lock_guard lock(mutex_);
        if (stopping_) return false;
        Sample& pending = pending_[hand];
        if (pending.valid && pending.address == address && target_ns <= pending.target_ns)
            return false;
        if (pending.address != address) ++epoch_[hand];
        pending.epoch = epoch_[hand];
        pending.valid = true;
        pending.retry_at = {};
        pending.hand = hand;
        pending.address = address;
        pending.target_ns = target_ns;
        pending.pose = pose;
        pending.linear_velocity = linear_velocity;
        pending.angular_velocity = angular_velocity;
        pending.linear_acceleration = linear_acceleration;
        pending.sequence = ++sequence_;
        dirty_[hand] = true;
        changed_.notify_one();
        return true;
    }

    void Invalidate(unsigned hand) {
        if (hand > 1) return;
        std::lock_guard lock(mutex_);
        if (stopping_) return;
        Sample& pending = pending_[hand];
        ++epoch_[hand];
        pending.valid = false;
        pending.retry_at = {};
        pending.hand = hand;
        pending.sequence = ++sequence_;
        dirty_[hand] = true;
        changed_.notify_one();
    }

    void Stop() {
        {
            std::lock_guard lock(mutex_);
            if (stopping_) return;
            stopping_ = true;
        }
        changed_.notify_all();
        if (worker_.joinable()) worker_.join();
    }

private:
    struct Sample {
        uint64_t epoch = 0;
        bool valid = false;
        std::chrono::steady_clock::time_point retry_at{};
        unsigned hand = 0;
        uint64_t address = 0;
        uint64_t sequence = 0;
        uint64_t target_ns = 0;
        ControllerPose pose{};
        std::array<float, 3> linear_velocity{};
        std::array<float, 3> angular_velocity{};
        std::array<float, 3> linear_acceleration{};
    };

    static uint64_t MonotonicNs() {
        using namespace std::chrono;
        return duration_cast<nanoseconds>(steady_clock::now().time_since_epoch()).count();
    }

    bool CurrentLocked(const Sample& sample) const {
        const auto& latest = pending_[sample.hand];
        return !stopping_ && CanPublishControllerPose(sample.target_ns, MonotonicNs(),
                                                      sample.sequence, latest.sequence, latest.valid);
    }

    void Run() {
        while (true) {
            std::array<Sample, 2> samples{};
            std::array<bool, 2> deliver{};
            {
                std::unique_lock lock(mutex_);
                using Clock = std::chrono::steady_clock;
                // One rejected hand must never sleep the other's worker.
                for (;;) {
                    if (stopping_) return;
                    auto due = Clock::time_point::max();
                    for (unsigned hand = 0; hand < 2; ++hand) {
                        if (dirty_[hand] && pending_[hand].retry_at < due)
                            due = pending_[hand].retry_at;
                    }
                    if (due <= Clock::now()) break;
                    if (due == Clock::time_point::max()) changed_.wait(lock);
                    else changed_.wait_until(lock, due);
                }
                const auto now = Clock::now();
                for (unsigned hand = 0; hand < 2; ++hand) {
                    if (!dirty_[hand] || pending_[hand].retry_at > now) continue;
                    samples[hand] = pending_[hand];
                    deliver[hand] = true;
                    dirty_[hand] = false;
                }
            }

            for (unsigned hand = 0; hand < 2; ++hand) {
                if (!deliver[hand] || !samples[hand].valid) continue;
                if (!EnsureBinder()) {
                    if (++service_misses_ == 1 || service_misses_ % 100 == 0) {
                        ALOGW("quest injection service unavailable hand=%u misses=%llu",
                              hand, (unsigned long long)service_misses_);
                    }
                    RequireRetry(samples[hand]);
                    continue;
                }
                // Service discovery and the other hand can block. Recheck
                // immediately before the first transaction, outside any IPC.
                {
                    std::lock_guard lock(mutex_);
                    if (!CurrentLocked(samples[hand])) continue;
                }
                const Delivery delivery = Publish(samples[hand]);
                if (delivery == Delivery::Accepted) service_misses_ = 0;
                if (delivery == Delivery::TransportError) DropBinder();
                if (delivery == Delivery::Rejected || delivery == Delivery::TransportError)
                    RequireRetry(samples[hand]);
            }
        }
    }

    void RequireRetry(const Sample& sample) {
        std::lock_guard lock(mutex_);
        // One retry, only for this exact still-current sample. A newer
        // submission cancels the delay and replaces the entire packet.
        if (sample.retry_at == std::chrono::steady_clock::time_point{} && CurrentLocked(sample)) {
            pending_[sample.hand].retry_at =
                std::chrono::steady_clock::now() + std::chrono::milliseconds(8);
            dirty_[sample.hand] = true;
        }
    }

    bool EnsureBinder() {
        if (binder_ != nullptr) return true;
        if (check_service_ == nullptr) {
            library_ = dlopen("libbinder_ndk.so", RTLD_NOW | RTLD_LOCAL);
            if (library_ == nullptr) return false;
            using CheckService = AIBinder* (*)(const char*);
            check_service_ = reinterpret_cast<CheckService>(
                    dlsym(library_, "AServiceManager_checkService"));
            if (check_service_ == nullptr) {
                check_service_ = reinterpret_cast<CheckService>(
                        dlsym(library_, "AServiceManager_getService"));
            }
            if (check_service_ == nullptr) return false;
        }
        if (binder_class_ == nullptr) {
            binder_class_ = AIBinder_Class_define(
                    kInjectionDescriptor, IgnoreCreate, IgnoreDestroy,
                    IgnoreTransact);
            if (binder_class_ == nullptr) return false;
        }
        AIBinder* candidate = check_service_(kInjectionServiceName);
        if (candidate == nullptr) return false;
        if (!AIBinder_associateClass(candidate, binder_class_)) {
            AIBinder_decStrong(candidate);
            return false;
        }
        binder_ = candidate;
        return true;
    }

    void DropBinder() {
        if (binder_ != nullptr) {
            AIBinder_decStrong(binder_);
            binder_ = nullptr;
        }
    }

    enum class Delivery { Accepted, Rejected, Partial, TransportError };

    Delivery Publish(const Sample& sample) {
        char device_id[32]{};
        std::snprintf(device_id, sizeof(device_id), "0x%llx",
                      (unsigned long long)sample.address);

        HeadPose3D at_delivery{sample.pose.orientation, sample.pose.position};
        const uint64_t receipt = MonotonicNs();
        if (!ControllerAtDelivery(at_delivery, sample.linear_velocity, sample.angular_velocity,
                                  sample.target_ns, receipt)) return Delivery::Rejected;
        const auto& position = at_delivery.position;
        const std::vector<float> orientation(
                at_delivery.rotation.begin(), at_delivery.rotation.end());
        const std::vector<float> linear_acceleration(
                sample.linear_acceleration.begin(),
                sample.linear_acceleration.end());
        const std::vector<float> linear_velocity(
                sample.linear_velocity.begin(),
                sample.linear_velocity.end());
        const std::vector<float> angular_velocity(
                sample.angular_velocity.begin(),
                sample.angular_velocity.end());

        // New samples within this epoch must not split a five-field pose.
        // An invalidation, age limit or a rejected field ends the batch.
        bool accepted = true, any = false, transport_error = false;
        auto send = [&](int field, const auto& data) {
            if (!accepted) return CallResult{};
            {
                std::lock_guard lock(mutex_);
                if (stopping_ || TrackingFrozen() || sample.epoch != epoch_[sample.hand] ||
                    !ControllerTargetFresh(sample.target_ns, MonotonicNs())) {
                    accepted = false;
                    return CallResult{};
                }
            }
            const auto r = CallRemotePoseField(binder_, device_id, field, data.data(),
                                               static_cast<int32_t>(data.size()));
            transport_error = r.transact != STATUS_OK;
            accepted = !transport_error && r.accepted;
            any |= r.accepted;
            return r;
        };
        const bool trace = CompatTrace();
        const uint64_t start = trace ? MonotonicNs() : 0;
        const auto position_result = send(0, position);
        const auto orientation_result = send(1, orientation);
        send(2, linear_acceleration);
        send(3, linear_velocity);
        send(4, angular_velocity);
        if (trace) {
            const auto finish = MonotonicNs();
            if (!accepted || finish - start >= 2'000'000ULL ||
                    sample.target_ns / 1'000'000 % 100 < 10) {
                const auto up = Rotate3(Inverse4(at_delivery.rotation), {0, 1, 0});
                ALOGI("VrxCompat delivery hand=%u target=%llu wait_us=%lld binder_us=%llu "
                      "ok=%d up=%.6f,%.6f,%.6f body_y=%.5f shift=%.6f,%.6f,%.6f",
                      sample.hand, (unsigned long long)sample.target_ns,
                      ((long long)receipt - (long long)sample.target_ns) / 1000,
                      (unsigned long long)((finish - start) / 1000), int(accepted),
                      up[0], up[1], up[2], position[1],
                      position[0]-sample.pose.position[0], position[1]-sample.pose.position[1],
                      position[2]-sample.pose.position[2]);
            }
        }
        if (accepted) {
            ++accepted_[sample.hand];
            if (accepted_[sample.hand] <= 3 ||
                    accepted_[sample.hand] % 300 == 0) {
                char orientation_w[24]{};
                ReadFourthFloat(
                        orientation_w, sizeof(orientation_w), orientation);
                ALOGI("quest injection hand=%u address=%llu frames=%llu "
                      "accepted=1 pos=%.3f,%.3f,%.3f "
                      "quat=%.3f,%.3f,%.3f,%s "
                      "linear_vel=%.3f,%.3f,%.3f angular_vel=%.3f,%.3f,%.3f target_ns=%llu delivery_us=%llu",
                      sample.hand, (unsigned long long)sample.address,
                      (unsigned long long)accepted_[sample.hand],
                      double(position[0]), double(position[1]),
                      double(position[2]), double(orientation[0]),
                      double(orientation[1]), double(orientation[2]),
                      orientation_w, double(linear_velocity[0]),
                      double(linear_velocity[1]), double(linear_velocity[2]),
                      double(angular_velocity[0]),
                      double(angular_velocity[1]),
                      double(angular_velocity[2]), (unsigned long long)sample.target_ns,
                      (unsigned long long)(receipt > sample.target_ns
                            ? (receipt - sample.target_ns) / 1000 : 0));
            }
            return Delivery::Accepted;
        }

        ++rejected_[sample.hand];
        if (rejected_[sample.hand] <= 5 || rejected_[sample.hand] % 60 == 0) {
            ALOGW("quest injection hand=%u address=%llu rejected=%llu "
                  "pos_transact=%d pos_header=%d pos_exception=%d "
                  "pos_accepted=%d quat_transact=%d quat_accepted=%d",
                  sample.hand, (unsigned long long)sample.address,
                  (unsigned long long)rejected_[sample.hand],
                  int(position_result.transact), int(position_result.header),
                  int(position_result.exception),
                  int(position_result.accepted),
                  int(orientation_result.transact),
                  int(orientation_result.accepted));
        }
        // Five independent setters. Never replay a partially applied pose.
        if (any) {
            if (transport_error) DropBinder();
            return Delivery::Partial;
        }
        return transport_error ? Delivery::TransportError : Delivery::Rejected;
    }

    std::mutex mutex_;
    std::condition_variable changed_;
    std::array<uint64_t, 2> epoch_{};
    std::array<Sample, 2> pending_{};
    std::array<bool, 2> dirty_{};
    uint64_t sequence_ = 0;
    bool stopping_ = false;
    void* library_ = nullptr;
    AIBinder* (*check_service_)(const char*) = nullptr;
    AIBinder_Class* binder_class_ = nullptr;
    AIBinder* binder_ = nullptr;
    uint64_t service_misses_ = 0;
    std::array<uint64_t, 2> accepted_{};
    std::array<uint64_t, 2> rejected_{};
    std::thread worker_;
};

QuestTrackingInjection::QuestTrackingInjection()
    : impl_(std::make_unique<Impl>()) {}

QuestTrackingInjection::~QuestTrackingInjection() = default;

bool QuestTrackingInjection::Submit(
        unsigned hand, uint64_t address, uint64_t target_ns, const ControllerPose& pose,
        const std::array<float, 3>& linear_velocity,
        const std::array<float, 3>& angular_velocity,
        const std::array<float, 3>& linear_acceleration) {
    return impl_->Submit(hand, address, target_ns, pose, linear_velocity, angular_velocity,
                         linear_acceleration);
}

void QuestTrackingInjection::Invalidate(unsigned hand) {
    impl_->Invalidate(hand);
}

void QuestTrackingInjection::Stop() {
    impl_->Stop();
}

}  // namespace vrx
