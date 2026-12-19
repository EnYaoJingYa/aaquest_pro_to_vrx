#include "vrx_meta_imu.h"

#include <android/log.h>
#include <algorithm>
#include <cerrno>
#include <cmath>
#include <limits>
#include <numeric>
#include <utility>

namespace vrx {
namespace {
using Rotation = std::array<double, 9>;
constexpr uint64_t kTemperatureStaleWarningNs = 30'000'000'000ULL;

bool ProperRotation(const Rotation& matrix) {
    constexpr double tolerance = 1e-6;
    for (size_t row = 0; row < 3; ++row) {
        const auto first = matrix.begin() + 3 * row;
        for (size_t column = 0; column <= row; ++column) {
            const double product = std::inner_product(first, first + 3,
                                                      matrix.begin() + 3 * column, 0.0);
            if (!std::isfinite(product) || std::abs(product - (row == column)) > tolerance)
                return false;
        }
    }
    const double determinant = matrix[0] * (matrix[4] * matrix[8] - matrix[5] * matrix[7]) -
        matrix[1] * (matrix[3] * matrix[8] - matrix[5] * matrix[6]) +
        matrix[2] * (matrix[3] * matrix[7] - matrix[4] * matrix[6]);
    return std::abs(determinant - 1.0) <= tolerance;
}

struct CalibratedSample {
    uint64_t capture_ns;
    uint64_t arrival_ns;
    std::array<double, 3> value;
};

std::array<float, 3> Rotate(const Rotation& matrix, const std::array<double, 3>& sample) {
    std::array<float, 3> result{};
    for (size_t i = 0; i < result.size(); ++i) {
        const double value = std::inner_product(sample.begin(), sample.end(), matrix.begin() + 3 * i, 0.0);
        result[i] = std::abs(value) <= std::numeric_limits<float>::max()
            ? static_cast<float>(value) : std::numeric_limits<float>::quiet_NaN();
    }
    return result;
}

class VrxMetaImuCodec final : public MetaImuCodec {
public:
    explicit VrxMetaImuCodec(VrxMetaImuBinding binding) : binding_(std::move(binding)) {}

    int Properties(meta::MotionSensorProperties& properties) const override {
        properties = binding_.properties;
        return 0;
    }

    int Configure(const meta::MotionStreamProperties& requested, int32_t& period_us) const override {
        if ((requested.field0_millihz && requested.field0_millihz != binding_.native_rate.field0_millihz) ||
            (requested.field1_millihz && requested.field1_millihz != binding_.native_rate.field1_millihz))
            return -ENOTSUP;
        period_us = binding_.source_period_us;
        return 0;
    }

    void Reset() override {
        ReportLosses();
        accel_count_ = 0;
        gyro_count_ = 0;
        last_gyro_capture_ = 0;
        epoch_start_ = 0;
    }

    int CheckReady() noexcept override {
        uint64_t capture_ns = 0;
        const int clock_status = ReadSensorClockNs(CLOCK_MONOTONIC, capture_ns);
        if (clock_status) return clock_status;
        float celsius = std::numeric_limits<float>::quiet_NaN();
        const int result = binding_.read_temperature_c(binding_.temperature_context.get(), capture_ns, celsius);
        if (result) return result;
        if (!std::isfinite(celsius)) return -ENODATA;
        last_temperature_c_ = celsius;
        last_temperature_ns_ = capture_ns;
        last_temperature_valid_ = true;
        return 0;
    }

    int Measure(const AndroidImuSample& sample, MetaHostImuMeasurement& output) noexcept override {
        if (!sample.capture_monotonic_ns || sample.capture_monotonic_ns > sample.arrival_monotonic_ns)
            return -ESTALE;
        if (sample.discard_through_boottime_ns != epoch_start_) {
            Reset();
            epoch_start_ = sample.discard_through_boottime_ns;
        }
        const int result = Pair(sample, output);
        if (sample.sensor == ImuSensor::gyro && ++window_gyros_ == 4096) ReportLosses();
        return result;
    }

private:
    // Count actual discards, not a pending gyro crossing a timing window.
    // Never log per sample on the acquisition thread.
    void ReportLosses() noexcept {
        if (no_prior_accel_ || accel_gap_ || temperature_unavailable_ ||
                temperature_held_ || temperature_stale_ || temperature_errors_) {
            __android_log_print(ANDROID_LOG_WARN, "VrxMetaImu",
                "pairing gyros=%u no_prior_accel=%u accel_gap=%u temp_unavailable=%u "
                "temp_held=%u temp_stale=%u temp_error=%u max_temp_age_ms=%llu pending_gyro=%zu",
                window_gyros_, no_prior_accel_, accel_gap_, temperature_unavailable_,
                temperature_held_, temperature_stale_, temperature_errors_,
                (unsigned long long)(max_temperature_hold_age_ns_ / 1000000ULL),
                gyro_count_);
        }
        window_gyros_ = no_prior_accel_ = accel_gap_ = temperature_unavailable_ = 0;
        temperature_held_ = temperature_stale_ = temperature_errors_ = 0;
        max_temperature_hold_age_ns_ = 0;
    }

    int Pair(const AndroidImuSample& sample, MetaHostImuMeasurement& output) noexcept {
        CalibratedSample value{sample.capture_monotonic_ns, sample.arrival_monotonic_ns, {}};
        for (size_t i = 0; i < value.value.size(); ++i) {
            value.value[i] = static_cast<double>(sample.uncalibrated[i]);
            if (binding_.bias_treatment == VrxImuBiasTreatment::subtract_android_estimate)
                value.value[i] -= sample.estimated_bias[i];
            if (!std::isfinite(value.value[i])) return -ENODATA;
        }
        if (sample.sensor == ImuSensor::accel) {
            if (accel_count_ && value.capture_ns <= accel_[accel_count_ - 1].capture_ns) return -ESTALE;
            if (accel_count_ == accel_.size()) return -EOVERFLOW;
            accel_[accel_count_++] = value;
        } else {
            if (value.capture_ns <= last_gyro_capture_) return -ESTALE;
            if (gyro_count_ == gyro_.size()) return -EOVERFLOW;
            last_gyro_capture_ = value.capture_ns;
            gyro_[gyro_count_++] = value;
        }
        return DrainReady(output);
    }

    int DrainReady(MetaHostImuMeasurement& output) noexcept override {
        // A discarded gyro (gap or missing temperature) cannot block a later
        // eligible gyro. Each retry consumes one entry of the 64-slot array.
        while (gyro_count_) {
            const size_t before = gyro_count_;
            const int status = PopOne(output);
            if (status || gyro_count_ == before) return status;
        }
        return 0;
    }

    int PopOne(MetaHostImuMeasurement& output) noexcept {
        // Emit in capture order and never extrapolate past the last accel.
        while (gyro_count_ && accel_count_ && gyro_[0].capture_ns < accel_[0].capture_ns) {
            std::move(gyro_.begin() + 1, gyro_.begin() + gyro_count_, gyro_.begin());
            --gyro_count_; // No earlier acceleration exists for interpolation.
            ++no_prior_accel_;
        }
        if (!gyro_count_ || !accel_count_ || gyro_[0].capture_ns > accel_[accel_count_ - 1].capture_ns)
            return 0;
        const auto gyro = gyro_[0];
        while (accel_count_ > 1 && accel_[1].capture_ns <= gyro.capture_ns) {
            std::move(accel_.begin() + 1, accel_.begin() + accel_count_, accel_.begin());
            --accel_count_;
        }
        const auto before = accel_[0];
        if (gyro.capture_ns != before.capture_ns && accel_count_ < 2) return 0;
        std::move(gyro_.begin() + 1, gyro_.begin() + gyro_count_, gyro_.begin());
        --gyro_count_;

        auto acceleration = before.value;
        uint64_t arrival_ns = std::max(gyro.arrival_ns, before.arrival_ns);
        if (gyro.capture_ns != before.capture_ns) {
            const auto& after = accel_[1];
            const uint64_t gap = after.capture_ns - before.capture_ns;
            if (gap > binding_.max_accel_gap_ns) {
                ++accel_gap_;
                return 0;
            }
            const auto fraction = static_cast<double>(gyro.capture_ns - before.capture_ns) /
                static_cast<double>(gap);
            for (size_t i = 0; i < acceleration.size(); ++i) {
                acceleration[i] = before.value[i] + fraction * (after.value[i] - before.value[i]);
            }
            arrival_ns = std::max(arrival_ns, after.arrival_ns);
        }
        float temperature_c = std::numeric_limits<float>::quiet_NaN();
        const int temperature = binding_.read_temperature_c(binding_.temperature_context.get(),
                                                            gyro.capture_ns, temperature_c);
        if (temperature == 0 && std::isfinite(temperature_c)) {
            last_temperature_c_ = temperature_c;
            last_temperature_ns_ = gyro.capture_ns;
            last_temperature_valid_ = true;
        } else if (last_temperature_valid_ && std::isfinite(last_temperature_c_)) {
            // Temperature changes slowly. A transient clock-bracket or AIDL
            // miss must not create an IMU gap that breaks visual-inertial
            // tracking; keep the most recent physical temperature reading.
            temperature_c = last_temperature_c_;
            ++temperature_held_;
            if (temperature != -EAGAIN) ++temperature_errors_;
            const uint64_t age = gyro.capture_ns >= last_temperature_ns_
                ? gyro.capture_ns - last_temperature_ns_ : 0;
            if (age > max_temperature_hold_age_ns_) max_temperature_hold_age_ns_ = age;
            if (age > kTemperatureStaleWarningNs) ++temperature_stale_;
        } else {
            if (temperature != -EAGAIN) ++temperature_errors_;
            if (temperature == -EAGAIN) {
                ++temperature_unavailable_;
                return 0;
            }
            if (temperature) return temperature;
            if (!std::isfinite(temperature_c)) return -ENODATA;
        }
        if (!std::isfinite(temperature_c)) return -ENODATA;
        output = {gyro.capture_ns, arrival_ns, temperature_c,
                  Rotate(binding_.device_from_android, acceleration),
                  Rotate(binding_.device_from_android, gyro.value)};
        return 1;
    }

    unsigned window_gyros_ = 0, no_prior_accel_ = 0, accel_gap_ = 0, temperature_unavailable_ = 0;
    unsigned temperature_held_ = 0, temperature_stale_ = 0, temperature_errors_ = 0;
    uint64_t max_temperature_hold_age_ns_ = 0;
    float last_temperature_c_ = std::numeric_limits<float>::quiet_NaN();
    uint64_t last_temperature_ns_ = 0;
    bool last_temperature_valid_ = false;
    VrxMetaImuBinding binding_;
    uint64_t epoch_start_ = 0;
    uint64_t last_gyro_capture_ = 0;
    std::array<CalibratedSample, 64> accel_{};
    std::array<CalibratedSample, 64> gyro_{};
    size_t accel_count_ = 0;
    size_t gyro_count_ = 0;
};
} // namespace

std::unique_ptr<MetaImuCodec> CreateVrxMetaImuCodec(VrxMetaImuBinding binding) {
    if (binding.source_period_us <= 0 || !binding.max_accel_gap_ns ||
            !binding.native_rate.field0_millihz || !binding.native_rate.field1_millihz ||
            !std::isfinite(binding.properties.sample_rate) || binding.properties.sample_rate <= 0 ||
            !binding.read_temperature_c || !ProperRotation(binding.device_from_android) ||
            (binding.bias_treatment != VrxImuBiasTreatment::raw &&
             binding.bias_treatment != VrxImuBiasTreatment::subtract_android_estimate)) return nullptr;
    return std::make_unique<VrxMetaImuCodec>(std::move(binding));
}
} // namespace vrx
