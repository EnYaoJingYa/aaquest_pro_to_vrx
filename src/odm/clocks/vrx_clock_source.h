#pragma once

#include <cstdint>
#include <string_view>
#include <vector>

namespace vrx {

template <typename T>
struct DriverReading {
    T value{};
    int error = 0;
};

struct CpuClockPolicy {
    uint32_t id;
    DriverReading<std::vector<uint32_t>> related_cpus;
    DriverReading<std::vector<uint32_t>> available_khz;
    DriverReading<uint32_t> hardware_max_khz;
    DriverReading<uint32_t> scaling_max_khz;
};

struct GpuClocks {
    DriverReading<std::vector<uint32_t>> available_hz;
    DriverReading<uint32_t> kgsl_max_hz;
    DriverReading<uint32_t> devfreq_max_hz;
};

// Each reading reports the driver data or the errno that prevented reading it.
// A failed read is distinct from any supported level or current clock limit.
DriverReading<std::vector<CpuClockPolicy>> ReadCpuClockPolicies(
    std::string_view sysfs = "/sys");
GpuClocks ReadGpuClocks(std::string_view sysfs = "/sys");

}  // namespace vrx
