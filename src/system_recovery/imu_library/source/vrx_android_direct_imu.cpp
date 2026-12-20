#include "vrx_android_imu.h"
#include "vrx_imu_startup_rate.h"

#include <android/hardware_buffer.h>
#include <android/log.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <limits>
#include <thread>

namespace vrx {
namespace {
// One 4 KiB page only held 39 samples (~38 ms at 1024 Hz). Leave
// headroom for a scheduler stall during camera attach and graphics tracing.
// The poll interval and capture timestamps are independent of capacity.
constexpr uint32_t direct_bytes = 4 * 4096;
constexpr size_t records_per_channel = direct_bytes / sizeof(ASensorEvent);
constexpr uint64_t cpu_usage = AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN;
constexpr char tag[] = "VrxDirectImu";
static_assert(sizeof(ASensorEvent) == 104 && offsetof(ASensorEvent, reserved0) == 12);
static_assert(records_per_channel == 157);

uint32_t PublishedCounter(const ASensorEvent& slot) noexcept {
    return static_cast<uint32_t>(__atomic_load_n(&slot.reserved0, __ATOMIC_ACQUIRE));
}
}  // namespace

AndroidDirectImuSource::~AndroidDirectImuSource() {
    Stop();
}

int AndroidDirectImuSource::Open(Channel& channel) {
    if (!ASensor_isDirectChannelTypeSupported(channel.sensor, ASENSOR_DIRECT_CHANNEL_TYPE_HARDWARE_BUFFER) ||
            ASensor_getHighestDirectReportRateLevel(channel.sensor) < ASENSOR_DIRECT_RATE_VERY_FAST)
        return -ENOTSUP;

    AHardwareBuffer_Desc descriptor{};
    descriptor.width = direct_bytes;
    descriptor.height = 1;
    descriptor.layers = 1;
    descriptor.format = AHARDWAREBUFFER_FORMAT_BLOB;
    descriptor.usage = AHARDWAREBUFFER_USAGE_SENSOR_DIRECT_DATA | cpu_usage;
    int status = AHardwareBuffer_allocate(&descriptor, &channel.buffer);
    if (status) return status;
    const int id = ASensorManager_createHardwareBufferDirectChannel(manager_, channel.buffer, direct_bytes);
    if (id <= 0) return id ? id : -EIO;
    channel.id = id;
    void* mapping = nullptr;
    status = AHardwareBuffer_lock(channel.buffer, cpu_usage, -1, nullptr, &mapping);
    if (status) return status;
    channel.records = static_cast<const ASensorEvent*>(mapping);
    const int token = ASensorManager_configureDirectReport(manager_, channel.sensor, channel.id,
                                                          ASENSOR_DIRECT_RATE_VERY_FAST);
    if (token <= 0) return token ? token : -EIO;
    channel.token = token;
    return 0;
}

int AndroidDirectImuSource::Start(int32_t requested_period_us) {
    if (manager_) return -EALREADY;
    if (requested_period_us != vrx_direct_imu_period_us) return -ENOTSUP;
    uint64_t qtimer_ticks = 0;
    const int clock = ReadVrxQTimer(qtimer_ticks);
    if (clock) return clock;
    manager_ = ASensorManager_getInstanceForPackage("android");
    if (!manager_) return -ENOTCONN;
    ASensorList sensors = nullptr;
    const int count = ASensorManager_getSensorList(manager_, &sensors);
    if (count <= 0 || !sensors) {
        Stop();
        return count < 0 ? count : -ENODEV;
    }
    // The pinned VRX 1154 calibration and SSC temperature both belong to
    // the ICM4x6xx. Bind those exact raw non-wakeup streams on every reopen.
    for (auto& channel : channels_) {
        const auto matches = [&channel](const ASensor* sensor) {
            if (!sensor || ASensor_getType(sensor) != channel.type || ASensor_isWakeUpSensor(sensor))
                return false;
            const char* name = ASensor_getName(sensor);
            const char* vendor = ASensor_getVendor(sensor);
            return name && vendor && std::strcmp(name, channel.name) == 0 &&
                std::strcmp(vendor, "TDK-Invensense") == 0;
        };
        const auto first = std::find_if(sensors, sensors + count, matches);
        if (first == sensors + count || std::find_if(first + 1, sensors + count, matches) != sensors + count) {
            const int result = first == sensors + count ? -ENODEV : -ENOTUNIQ;
            __android_log_print(ANDROID_LOG_ERROR, tag, "IMU calibration sensor=%s result=%d",
                                channel.name, result);
            Stop();
            return result;
        }
        channel.sensor = *first;
    }
    opened_after_qtimer_ns_ = VrxQTimerNanoseconds(qtimer_ticks);
    for (auto& channel : channels_) {
        const int status = Open(channel);
        if (status) {
            Stop();
            return status;
        }
    }
    const int status = CheckNativeRate();
    if (status) Stop();
    return status;
}

int AndroidDirectImuSource::CheckNativeRate() {
    std::array<StartupRate, 2> observations{};
    const auto observe = [](void* context, const AndroidImuSample& sample) noexcept -> int {
        auto& readings = *static_cast<decltype(observations)*>(context);
        auto& target = readings[sample.sensor == ImuSensor::gyro ? 0 : 1];
        return target.Observe(sample.capture_monotonic_ns) ? 0 : -ESTALE;
    };
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(250);
    while (std::chrono::steady_clock::now() < deadline) {
        const int read = ReadAvailable(observe, &observations, 20);
        if (read < 0) return read;
        if (observations[0].ReadyWith(observations[1])) return 0;
        if (observations[0].Slow() || observations[1].Slow()) break;
    }
    if (observations[0].Slow() || observations[1].Slow() ||
        (observations[0].Period() && observations[1].Period())) {
        __android_log_print(ANDROID_LOG_ERROR, tag,
            "direct report rate mismatch requested_hz=1024 gyro_ns=%llu accel_ns=%llu",
            static_cast<unsigned long long>(observations[0].Period()),
            static_cast<unsigned long long>(observations[1].Period()));
        return -ERANGE;
    }
    __android_log_write(ANDROID_LOG_ERROR, tag, "direct report produced no usable sample pair");
    return -ETIMEDOUT;
}

int AndroidDirectImuSource::Read(Channel& channel, ASensorEvent& event) {
    const auto& slot = channel.records[channel.slot];
    const auto& preceding = channel.records[(channel.slot + records_per_channel - 1) % records_per_channel];
    const uint32_t expected = channel.last_counter == std::numeric_limits<uint32_t>::max()
        ? 1 : channel.last_counter + 1;
    const uint32_t before = PublishedCounter(slot);
    if (before != expected) {
        // The previous slot must retain the last consumed counter until the
        // writer has gone all the way around this ring.
        return PublishedCounter(preceding) == channel.last_counter ? 0 : -EOVERFLOW;
    }
    std::memcpy(&event, &slot, sizeof(event));
    // The writer updates the payload before publishing its counter. Check
    // the preceding slot too, which exposes an in-progress overwrite.
    __atomic_thread_fence(__ATOMIC_ACQ_REL);
    if (PublishedCounter(slot) != before || PublishedCounter(preceding) != channel.last_counter)
        return -EOVERFLOW;
    if (event.version != sizeof(ASensorEvent) || event.sensor != channel.token ||
            event.type != channel.type) return -EPROTO;
    if (event.timestamp <= channel.last_timestamp) {
        __android_log_print(ANDROID_LOG_ERROR, tag,
            "non-increasing sensor timestamp type=%d counter=%u capture=%lld previous=%lld",
            channel.type, before, static_cast<long long>(event.timestamp),
            static_cast<long long>(channel.last_timestamp));
        return -ESTALE;
    }
    channel.last_counter = before;
    channel.last_timestamp = event.timestamp;
    channel.slot = (channel.slot + 1) % records_per_channel;
    return 1;
}

int AndroidDirectImuSource::ReadAvailable(ConsumeAndroidImu consume, void* context, int timeout_ms) {
    if (!manager_) return -ENOTCONN;
    if (!consume || timeout_ms < 0) return -EINVAL;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    std::array<ASensorEvent, 2 * records_per_channel> events;
    size_t count = 0;
    do {
        for (auto& channel : channels_) {
            for (size_t i = 0; i < records_per_channel; ++i) {
                const int result = Read(channel, events[count]);
                if (result < 0) return result;
                if (!result) break;
                ++count;
            }
        }
        if (count || !timeout_ms || std::chrono::steady_clock::now() >= deadline) break;
        uint64_t ticks = 0;
        const int clock = ReadVrxQTimer(ticks);
        if (clock) return clock;
        const auto delay = DirectPollDelayNs(channels_[1].last_timestamp, channels_[0].last_timestamp,
                                             VrxQTimerNanoseconds(ticks));
        std::this_thread::sleep_until(std::min(deadline, std::chrono::steady_clock::now() +
                                              std::chrono::nanoseconds(delay)));
    } while (true);
    if (!count) return 0;

    // The Lenovo direct ring carries nanoseconds on the QTimer epoch.
    // Translate its elapsed time to the Android clock using one bounded
    // observation, and use BOOTTIME to detect suspend between batches.
    uint64_t before_ns = 0, boot_before = 0, boot_after = 0, arrival_ns = 0, qtimer_ticks = 0;
    // A scheduling pause during clock sampling must not consume an entire
    // batch without a timestamp. Only retry the observation, never the reads.
    uint64_t boot_ns = 0;
    SensorClockOffset offset{};
    int status = 0;
    for (unsigned attempt = 0; attempt < 3; ++attempt) {
        status = ReadSensorClockNs(CLOCK_MONOTONIC, before_ns);
        if (!status) status = ReadSensorClockNs(CLOCK_BOOTTIME, boot_before);
        if (!status) status = ReadVrxQTimer(qtimer_ticks);
        if (!status) status = ReadSensorClockNs(CLOCK_BOOTTIME, boot_after);
        if (!status) status = ReadSensorClockNs(CLOCK_MONOTONIC, arrival_ns);
        if (status) return status;
        if (boot_after < boot_before) return -ESTALE;
        // An inner BOOTTIME interval wider than the full outer MONOTONIC
        // interval and the allowed bracket can straddle suspend. Its
        // midpoint need not belong to either epoch. Reject this entire
        // batch through the existing continuity recovery path; do not
        // reinterpret its queued QTimer samples using a later epoch.
        const uint64_t boot_width = boot_after - boot_before;
        if (arrival_ns >= before_ns && boot_width > sensor_clock_bracket_max_ns &&
                boot_width > arrival_ns - before_ns) return -ESTALE;
        boot_ns = boot_before + boot_width / 2;
        status = GetSensorClockOffset(before_ns, boot_ns, arrival_ns, offset);
        if (status != -EAGAIN) break;
    }
    if (status) return status == -EAGAIN ? -ESTALE : status;
    const uint64_t qtimer_ns = VrxQTimerNanoseconds(qtimer_ticks);
    status = boot_clock_.Observe(boot_ns, arrival_ns, offset);
    if (status == -ESTALE) return 0;
    if (status) return status;

    std::sort(events.begin(), events.begin() + count, [](const ASensorEvent& a, const ASensorEvent& b) {
        if (a.timestamp != b.timestamp) return a.timestamp < b.timestamp;
        return a.type > b.type;  // Accel precedes gyro on a shared capture tick.
    });
    int delivered = 0;
    for (size_t index = 0; index < count; ++index) {
        const auto& event = events[index];
        const bool gyro = event.type == ASENSOR_TYPE_GYROSCOPE_UNCALIBRATED;
        const auto& raw = gyro ? event.uncalibrated_gyro : event.uncalibrated_acceleration;
        const auto capture_qtimer_ns = static_cast<uint64_t>(event.timestamp);
        // A newly started channel can receive a pending driver sample.
        // Keep samples on their side of the physical channel restart.
        if (capture_qtimer_ns <= opened_after_qtimer_ns_) continue;
        if (capture_qtimer_ns > qtimer_ns || qtimer_ns - capture_qtimer_ns >= boot_ns) {
            __android_log_print(ANDROID_LOG_ERROR, tag,
                "invalid QTimer capture type=%d capture=%llu observed=%llu boottime=%llu",
                event.type, static_cast<unsigned long long>(capture_qtimer_ns),
                static_cast<unsigned long long>(qtimer_ns),
                static_cast<unsigned long long>(boot_ns));
            return -ESTALE;
        }
        const uint64_t capture_boot_ns = boot_ns - (qtimer_ns - capture_qtimer_ns);
        AndroidImuSample sample{gyro ? ImuSensor::gyro : ImuSensor::accel, static_cast<int64_t>(capture_boot_ns),
                                {raw.uncalib[0], raw.uncalib[1], raw.uncalib[2]},
                                {raw.bias[0], raw.bias[1], raw.bias[2]},
                                0, arrival_ns, boot_clock_.DiscardThrough()};
        const auto finite = [](float value) { return std::isfinite(value); };
        if (!std::all_of(sample.uncalibrated.begin(), sample.uncalibrated.end(), finite) ||
                !std::all_of(sample.estimated_bias.begin(), sample.estimated_bias.end(), finite))
            return -ENODATA;
        status = boot_clock_.ToMonotonic(capture_boot_ns, sample.capture_monotonic_ns);
        if (status == -ESTALE) continue;
        if (status) return status;
        if (sample.capture_monotonic_ns > arrival_ns) return -ESTALE;
        status = consume(context, sample);
        if (status) return status;
        ++delivered;
    }
    return delivered;
}

int AndroidDirectImuSource::Stop() {
    int error = 0;
    for (auto& channel : channels_) {
        if (channel.token) {
            const int status = ASensorManager_configureDirectReport(manager_, channel.sensor, channel.id,
                                                                    ASENSOR_DIRECT_RATE_STOP);
            if (status && !error) error = status < 0 ? status : -EPROTO;
        }
        if (channel.id) ASensorManager_destroyDirectChannel(manager_, channel.id);
        if (channel.records) {
            const int status = AHardwareBuffer_unlock(channel.buffer, nullptr);
            if (status && !error) error = status;
        }
        if (channel.buffer) AHardwareBuffer_release(channel.buffer);
        channel = Channel{channel.type, channel.name};
    }
    manager_ = nullptr;
    boot_clock_ = {};
    opened_after_qtimer_ns_ = 0;
    return error;
}
}  // namespace vrx
