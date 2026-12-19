#include "vrx_meta_imu.h"
#include "vrx_ssc_temperature_sample.h"

#include <aidl/vrx/hardware/imutemperature/IImuTemperature.h>
#include <android/binder_manager.h>

#include <array>
#include <cerrno>
#include <cmath>
#include <condition_variable>
#include <mutex>
#include <thread>

namespace vrx {
namespace {
constexpr uint64_t max_sample_age_ns = 2'500'000'000;
constexpr uint64_t max_sample_delivery_ns = 500'000'000;
constexpr uint64_t temperature_clock_bracket_max_ns = 1'000'000;
constexpr uint64_t max_future_temperature_ns = 250'000'000;
constexpr uint64_t request_period_ns = 250'000'000;
using aidl::vrx::hardware::imutemperature::IImuTemperature;
using aidl::vrx::hardware::imutemperature::TemperatureSample;

class TemperatureReader {
public:
    TemperatureReader() : worker_(&TemperatureReader::RequestLoop, this) {}
    ~TemperatureReader() {
        {
            const std::lock_guard lock(mutex_);
            stopping_ = true;
        }
        wake_.notify_one();
        worker_.join();
    }

    static int Read(void* context, uint64_t capture, float& celsius) noexcept {
        return static_cast<TemperatureReader*>(context)->ReadAt(capture, celsius);
    }

private:
    int ReadAt(uint64_t capture, float& celsius) noexcept {
        uint64_t observed = 0, counter = 0;
        const int status = ObserveSscTemperatureClock(
            [](uint64_t& before, uint64_t& ticks, uint64_t& after) noexcept {
                int result = ReadSensorClockNs(CLOCK_MONOTONIC, before);
                if (!result) result = ReadVrxQTimer(ticks);
                if (!result) result = ReadSensorClockNs(CLOCK_MONOTONIC, after);
                return result;
            }, temperature_clock_bracket_max_ns, observed, counter);
        if (status) return status;

        std::array<SscTemperatureSample, 2> samples;
        {
            const std::lock_guard lock(mutex_);
            if (!request_pending_ && observed >= next_request_) {
                next_request_ = observed + request_period_ns;
                request_pending_ = true;
                wake_.notify_one();
            }
            if (error_) return error_;
            samples = samples_;
        }
        // The async reply can arrive slightly after the IMU capture it will
        // describe. Temperature is a slow physical signal: allow a bounded
        // forward tolerance so clock jitter does not discard a valid sample
        // (and therefore every IMU sample until the next observation).
        for (const auto& sample : samples) {
            if (!sample.ssc_ticks || sample.ssc_ticks > counter) continue;
            const uint64_t elapsed = VrxQTimerNanoseconds(counter - sample.ssc_ticks);
            if (elapsed > max_sample_age_ns || elapsed >= observed) continue;
            const uint64_t sampled = observed - elapsed;
            if ((sampled > capture && sampled - capture > max_future_temperature_ns) ||
                    sampled > sample.received_monotonic_ns ||
                    sample.received_monotonic_ns - sampled > max_sample_delivery_ns) continue;
            celsius = sample.celsius;
            return 0;
        }
        return -EAGAIN;
    }

    void RequestLoop() {
        const std::string instance = std::string(IImuTemperature::descriptor) + "/default";
        std::shared_ptr<IImuTemperature> service;
        std::unique_lock lock(mutex_);
        while (true) {
            wake_.wait(lock, [this] { return request_pending_ || stopping_; });
            if (stopping_) return;
            // Only the worker touches Binder. The IMU event thread can always
            // read the previous observation while a transaction is in flight.
            lock.unlock();
            if (!service) {
                ndk::SpAIBinder binder(AServiceManager_checkService(instance.c_str()));
                if (binder.get()) service = IImuTemperature::fromBinder(binder);
            }
            std::optional<SscTemperatureSample> received;
            int error = 0;
            if (service) {
                TemperatureSample sample;
                const auto status = service->getLatest(&sample);
                if (status.isOk()) {
                    if (sample.sscTicks <= 0 || sample.receivedMonotonicNs <= 0 ||
                            !std::isfinite(sample.celsius)) error = -EBADMSG;
                    else received = SscTemperatureSample{static_cast<uint64_t>(sample.sscTicks),
                        static_cast<uint64_t>(sample.receivedMonotonicNs), sample.celsius};
                } else if (status.getStatus() == STATUS_DEAD_OBJECT) {
                    service.reset();
                    error = -EPIPE;
                } else if (status.getExceptionCode() != EX_SERVICE_SPECIFIC ||
                        status.getServiceSpecificError() != -ENODATA) {
                    error = status.getExceptionCode() == EX_SECURITY ? -EACCES : -EIO;
                }
            } else {
                // A missing provider is a service failure, not a fresh sample
                // or a transient empty response from a connected provider.
                error = -ENOTCONN;
            }
            lock.lock();
            // A transient lack of a new Binder sample does not invalidate an
            // earlier physical observation. ReadAt independently enforces its
            // age and capture-time limits; genuine service errors still win.
            if (received) InsertSscTemperatureSample(samples_, *received);
            error_ = error;
            request_pending_ = false;
        }
    }

    std::mutex mutex_;
    std::condition_variable wake_;
    uint64_t next_request_ = 0;
    std::array<SscTemperatureSample, 2> samples_{};
    int error_ = 0;
    bool request_pending_ = false;
    bool stopping_ = false;
    std::thread worker_;
};
} // namespace

void BindVrxSscImuTemperature(VrxMetaImuBinding& binding) {
    binding.temperature_context = std::make_shared<TemperatureReader>();
    binding.read_temperature_c = TemperatureReader::Read;
}
} // namespace vrx
