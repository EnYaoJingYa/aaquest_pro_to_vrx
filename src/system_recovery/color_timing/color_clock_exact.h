#pragma once
#include "vrx_qvr_camera.h"
#include "vrx_sensor_time.h"
namespace vrx {
struct VrxColorTiming {
    uint64_t first_row_start_ns;
    uint64_t center_exposure_ns;
    uint64_t readout_ns;
    bool measured_readout;
};

// Each native image has its own exposure and SOF_BOOT_TS. Convert the first
// row before applying the factory device-minus-camera correction exactly once.
class VrxColorClock {
public:
    int Convert(const QvrColorPair& pair, const std::array<int64_t, 2>& offsets_ns,
                const std::array<uint64_t, 2>& factory_readout_ns, uint64_t tolerance_ns,
                std::array<VrxColorTiming, 2>& output) noexcept {
        constexpr uint64_t period_ns = 1'000'000'000 / 90;
        if (!tolerance_ns || tolerance_ns >= period_ns / 2) return -EINVAL;
        const auto& sample = pair.clocks;
        if (sample.status) return sample.status;
        const uint64_t arrival = sample.read_end_monotonic_ns;
        if (!sample.read_begin_monotonic_ns || arrival < sample.read_begin_monotonic_ns)
            return -ESTALE;
        SensorClockOffset bracket{};
        const uint64_t after = sample.read_after_boottime_monotonic_ns;
        int status = GetSensorClockOffset(arrival, sample.read_end_boottime_ns, after, bracket);
        if (!status) status = clock_.Observe(sample.read_end_boottime_ns, after, bracket);
        if (status) return status;
        std::array<VrxColorTiming, 2> ready{};
        for (size_t i = 0; i < ready.size(); ++i) {
            const auto exposure = pair.exposures[i];
            if (!exposure.duration_ns || exposure.sensitivity_iso <= 0) return -ENODATA;
            const auto skew = pair.readouts[i];
            if (skew.sensor_skew_ns < 0 || skew.output_skew_ns < 0) return -ERANGE;
            const uint64_t readout = skew.output_skew_ns
                ? static_cast<uint64_t>(skew.output_skew_ns) : factory_readout_ns[i];
            if (!readout || readout >= period_ns) return -ERANGE;
            uint64_t start = 0;
            status = clock_.ToMonotonic(pair.timestamps[i], start);
            if (!status) status = AlignCameraCaptureTime(start, arrival, offsets_ns[i], start);
            if (status) return status;
            const uint64_t midpoint = (readout + exposure.duration_ns) / 2;
            if (midpoint > arrival - start || start <= previous_[i].first_row_start_ns ||
                    start + midpoint <= previous_[i].center_exposure_ns) return -ESTALE;
            ready[i] = {start, start + midpoint, readout, skew.output_skew_ns != 0};
        }
        const auto a = ready[0].center_exposure_ns;
        const auto b = ready[1].center_exposure_ns;
        if ((a > b ? a - b : b - a) > tolerance_ns) return -ESTALE;
        previous_ = ready;
        output = ready;
        return 0;
    }

private:
    SensorBootClock clock_;
    std::array<VrxColorTiming, 2> previous_{};
};

}
