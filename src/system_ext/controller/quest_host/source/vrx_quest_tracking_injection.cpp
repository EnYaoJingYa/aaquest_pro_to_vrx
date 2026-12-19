#include "vrx_quest_tracking_injection.h"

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
            AParcel_readBool(reply, &result.accepted);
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

    bool Submit(unsigned hand, uint64_t address, const ControllerPose& pose,
                const std::array<float, 3>& linear_velocity,
                const std::array<float, 3>& angular_velocity,
                const std::array<float, 3>& linear_acceleration) {
        if (hand > 1 || !address) return false;
        std::lock_guard lock(mutex_);
        if (stopping_) return false;
        Sample& pending = pending_[hand];
        pending.valid = true;
        pending.hand = hand;
        pending.address = address;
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
        pending.valid = false;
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
        bool valid = false;
        unsigned hand = 0;
        uint64_t address = 0;
        uint64_t sequence = 0;
        ControllerPose pose{};
        std::array<float, 3> linear_velocity{};
        std::array<float, 3> angular_velocity{};
        std::array<float, 3> linear_acceleration{};
    };

    void Run() {
        while (true) {
            std::array<Sample, 2> samples{};
            std::array<bool, 2> deliver{};
            {
                std::unique_lock lock(mutex_);
                changed_.wait(lock, [&] {
                    return stopping_ || dirty_[0] || dirty_[1];
                });
                if (stopping_) break;
                for (unsigned hand = 0; hand < 2; ++hand) {
                    if (!dirty_[hand]) continue;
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
                    {
                        std::unique_lock lock(mutex_);
                        if (!stopping_) {
                            changed_.wait_for(lock, std::chrono::milliseconds(100));
                        }
                    }
                    RequireRetry(samples[hand]);
                    continue;
                }
                if (Publish(samples[hand])) {
                    service_misses_ = 0;
                } else {
                    DropBinder();
                    RequireRetry(samples[hand]);
                }
            }
        }
    }

    void RequireRetry(const Sample& sample) {
        std::lock_guard lock(mutex_);
        if (!stopping_ && pending_[sample.hand].sequence == sample.sequence) {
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

    bool Publish(const Sample& sample) {
        char device_id[32]{};
        std::snprintf(device_id, sizeof(device_id), "0x%llx",
                      (unsigned long long)sample.address);

        const std::vector<float> position(
                sample.pose.position.begin(), sample.pose.position.end());
        const std::vector<float> orientation(
                sample.pose.orientation.begin(), sample.pose.orientation.end());
        const std::vector<float> linear_acceleration(
                sample.linear_acceleration.begin(),
                sample.linear_acceleration.end());
        const std::vector<float> linear_velocity(
                sample.linear_velocity.begin(),
                sample.linear_velocity.end());
        const std::vector<float> angular_velocity(
                sample.angular_velocity.begin(),
                sample.angular_velocity.end());

        const CallResult position_result = CallRemotePoseField(
                binder_, device_id, 0, position.data(),
                static_cast<int32_t>(position.size()));
        const CallResult orientation_result = CallRemotePoseField(
                binder_, device_id, 1, orientation.data(),
                static_cast<int32_t>(orientation.size()));
        const CallResult acceleration_result = CallRemotePoseField(
                binder_, device_id, 2, linear_acceleration.data(),
                static_cast<int32_t>(linear_acceleration.size()));
        const CallResult linear_velocity_result = CallRemotePoseField(
                binder_, device_id, 3, linear_velocity.data(),
                static_cast<int32_t>(linear_velocity.size()));
        const CallResult angular_velocity_result = CallRemotePoseField(
                binder_, device_id, 4, angular_velocity.data(),
                static_cast<int32_t>(angular_velocity.size()));

        const bool accepted =
                position_result.transact == STATUS_OK && position_result.accepted &&
                orientation_result.transact == STATUS_OK &&
                orientation_result.accepted &&
                acceleration_result.transact == STATUS_OK &&
                acceleration_result.accepted &&
                linear_velocity_result.transact == STATUS_OK &&
                linear_velocity_result.accepted &&
                angular_velocity_result.transact == STATUS_OK &&
                angular_velocity_result.accepted;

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
                      "linear_vel=%.3f,%.3f,%.3f angular_vel=%.3f,%.3f,%.3f",
                      sample.hand, (unsigned long long)sample.address,
                      (unsigned long long)accepted_[sample.hand],
                      double(position[0]), double(position[1]),
                      double(position[2]), double(orientation[0]),
                      double(orientation[1]), double(orientation[2]),
                      orientation_w, double(linear_velocity[0]),
                      double(linear_velocity[1]), double(linear_velocity[2]),
                      double(angular_velocity[0]),
                      double(angular_velocity[1]),
                      double(angular_velocity[2]));
            }
            return true;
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
        return position_result.transact == STATUS_OK &&
               orientation_result.transact == STATUS_OK &&
               acceleration_result.transact == STATUS_OK &&
               linear_velocity_result.transact == STATUS_OK &&
               angular_velocity_result.transact == STATUS_OK;
    }

    std::mutex mutex_;
    std::condition_variable changed_;
    std::array<Sample, 2> pending_{};
    std::array<bool, 2> dirty_{};
    uint64_t sequence_ = 0;
    bool stopping_ = false;
    std::thread worker_;

    void* library_ = nullptr;
    AIBinder* (*check_service_)(const char*) = nullptr;
    AIBinder_Class* binder_class_ = nullptr;
    AIBinder* binder_ = nullptr;
    uint64_t service_misses_ = 0;
    std::array<uint64_t, 2> accepted_{};
    std::array<uint64_t, 2> rejected_{};
};

QuestTrackingInjection::QuestTrackingInjection()
    : impl_(std::make_unique<Impl>()) {}

QuestTrackingInjection::~QuestTrackingInjection() = default;

bool QuestTrackingInjection::Submit(
        unsigned hand, uint64_t address, const ControllerPose& pose,
        const std::array<float, 3>& linear_velocity,
        const std::array<float, 3>& angular_velocity,
        const std::array<float, 3>& linear_acceleration) {
    return impl_->Submit(hand, address, pose, linear_velocity, angular_velocity,
                         linear_acceleration);
}

void QuestTrackingInjection::Invalidate(unsigned hand) {
    impl_->Invalidate(hand);
}

void QuestTrackingInjection::Stop() {
    impl_->Stop();
}

}  // namespace vrx
