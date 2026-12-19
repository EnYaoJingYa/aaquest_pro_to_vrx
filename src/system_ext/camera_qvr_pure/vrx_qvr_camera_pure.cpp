#include "vrx_qvr_camera.h"
#include "vrx_sensor_time.h"

#include <cerrno>
#include <cstring>
#include <limits>

namespace vrx {

int DecodeQvrCameraTiming(uint64_t timestamp, const QvrCameraMetadata& metadata,
                          QvrCameraTiming& output) noexcept {
    uint32_t duration = 0;
    std::memcpy(&duration, metadata.exposure.data(), sizeof(duration));
    if (!timestamp || !duration) return -ENODATA;
    if (timestamp > std::numeric_limits<uint64_t>::max() - duration) return -EOVERFLOW;
    output = {timestamp, timestamp + (duration >> 1), timestamp + duration, duration};
    return 0;
}

int QvrCaptureMonotonic(uint64_t captured_ns, QvrCameraTimestampSource source,
                        const QvrCameraClockSample& sample, uint64_t& output) noexcept {
    if (sample.status) return sample.status;
    if (!captured_ns || !sample.read_end_monotonic_ns) return -ENODATA;
    uint64_t converted = captured_ns;
    switch (source) {
    case QvrCameraTimestampSource::monotonic:
        break;
    case QvrCameraTimestampSource::boottime: {
        SensorClockOffset offset{};
        const int status = GetSensorClockOffset(sample.read_end_monotonic_ns, sample.read_end_boottime_ns,
                                                 sample.read_after_boottime_monotonic_ns, offset);
        if (status) return status;
        const int converted_status = offset.ToMonotonic(captured_ns, converted);
        if (converted_status) return converted_status;
        break;
    }
    default:
        return -ENODATA;
    }
    if (converted > sample.read_end_monotonic_ns) return -ESTALE;
    output = converted;
    return 0;
}

int SplitQvrCameraY8(const QvrCameraFrame& frame, const QvrCameraLayout& layout,
                     const QvrCameraCalibration& sensor, std::array<QvrCameraPlane, 2>& planes) {
    planes = {};
    if (layout.format != "y8" || (layout.arrangement != "horizontal" && layout.arrangement != "vertical")) {
        return -ENOTSUP;
    }
    const bool horizontal = layout.arrangement == "horizontal";
    const size_t width = sensor.width;
    const size_t height = sensor.height;
    if (!width || !height || frame.width != uint64_t{width} * (horizontal ? 2 : 1) ||
            frame.height != uint64_t{height} * (horizontal ? 1 : 2)) {
        return -EINVAL;
    }
    const size_t stride = frame.width;
    if (frame.height > std::numeric_limits<size_t>::max() / stride || frame.pixels.size() <= 0 ||
            static_cast<size_t>(frame.pixels.size()) != stride * frame.height) {
        return -ENOTSUP;
    }
    const size_t extent = (height - 1) * stride + width;
    const size_t offset = horizontal ? width : height * stride;
    planes = {{{frame.pixels.first(extent), frame.width}, {frame.pixels.subspan(offset, extent), frame.width}}};
    return 0;
}

} // namespace vrx
