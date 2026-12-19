#pragma once

#include "vrx_sensor_time.h"

#include <android/sensor.h>

#include <array>
#include <cstdint>
#include <optional>

namespace vrx {

enum class ImuSensor { gyro, accel };

struct AndroidImuSample {
    ImuSensor sensor;
    // Android sensor timestamps use elapsedRealtimeNano, including suspend.
    int64_t boottime_ns;
    std::array<float, 3> uncalibrated;
    std::array<float, 3> estimated_bias;
    uint64_t capture_monotonic_ns;
    uint64_t arrival_monotonic_ns;
};

using ConsumeAndroidImu = int (*)(void*, const AndroidImuSample&) noexcept;

// Own one subscription on the calling thread. Samples retain Android sensor
// coordinates, units, independent timestamps and the reported bias estimates.
class AndroidImuSource {
public:
    AndroidImuSource() = default;
    ~AndroidImuSource();
    AndroidImuSource(const AndroidImuSource&) = delete;
    AndroidImuSource& operator=(const AndroidImuSource&) = delete;

    int Start(int32_t requested_period_us);
    int ReadAvailable(ConsumeAndroidImu consume, void* context, int timeout_ms);
    void Stop();
    int32_t PeriodUs() const { return period_us_; }

private:
    ASensorManager* manager_ = nullptr;
    ALooper* looper_ = nullptr;
    ASensorEventQueue* queue_ = nullptr;
    const ASensor* gyro_ = nullptr;
    const ASensor* accel_ = nullptr;
    int64_t last_gyro_ = 0;
    int64_t last_accel_ = 0;
    SensorBootClock boot_clock_;
    int32_t period_us_ = 0;
};

}  // namespace vrx
