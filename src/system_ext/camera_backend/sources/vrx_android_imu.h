#pragma once

#include "vrx_sensor_time.h"

#include <android/sensor.h>

#include <array>
#include <cstdint>
#include <optional>

struct AHardwareBuffer;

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
    uint64_t discard_through_boottime_ns = 0;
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

// VRX 1154 QVR uses a 4 KiB Gralloc direct channel per IMU stream.
inline constexpr int32_t vrx_direct_imu_period_us = 977;
inline constexpr uint32_t vrx_direct_imu_rate_millihz = 1'024'000;

class AndroidDirectImuSource {
public:
    AndroidDirectImuSource() = default;
    ~AndroidDirectImuSource();
    AndroidDirectImuSource(const AndroidDirectImuSource&) = delete;
    AndroidDirectImuSource& operator=(const AndroidDirectImuSource&) = delete;

    int Start(int32_t requested_period_us);
    int ReadAvailable(ConsumeAndroidImu consume, void* context, int timeout_ms);
    int Stop();

private:
    struct Channel {
        int32_t type;
        const char* name;
        const ASensor* sensor = nullptr;
        AHardwareBuffer* buffer = nullptr;
        const ASensorEvent* records = nullptr;
        int id = 0;
        int token = 0;
        size_t slot = 0;
        uint32_t last_counter = 0;
        int64_t last_timestamp = 0;
    };

    int Open(Channel& channel);
    int CheckNativeRate();
    static int Read(Channel& channel, ASensorEvent& event);

    ASensorManager* manager_ = nullptr;
    std::array<Channel, 2> channels_{{
        {ASENSOR_TYPE_ACCELEROMETER_UNCALIBRATED, "icm4x6xx Accelerometer-Uncalibrated Non-wakeup"},
        {ASENSOR_TYPE_GYROSCOPE_UNCALIBRATED, "icm4x6xx Gyroscope-Uncalibrated Non-wakeup"}
    }};
    SensorBootClock boot_clock_;
    uint64_t opened_after_qtimer_ns_ = 0;
};

}  // namespace vrx
