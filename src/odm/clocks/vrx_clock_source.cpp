#include "vrx_clock_source.h"

#include <algorithm>
#include <cerrno>
#include <charconv>
#include <cstdio>
#include <dirent.h>
#include <memory>
#include <string>
#include <system_error>

namespace vrx {
namespace {

using Numbers = std::vector<uint32_t>;

DriverReading<Numbers> ReadNumbers(const std::string& path, uint32_t minimum) {
    std::FILE* file = std::fopen(path.c_str(), "rb");
    if (file == nullptr) {
        return {{}, errno};
    }
    // Each sysfs attribute is emitted in one page. Reject overlong input.
    char buffer[65536];
    const size_t size = std::fread(buffer, 1, sizeof(buffer), file);
    const int read_error = std::ferror(file) ? errno : 0;
    std::fclose(file);
    if (read_error != 0) {
        return {{}, read_error};
    }
    if (size == sizeof(buffer)) {
        return {{}, EOVERFLOW};
    }

    constexpr std::string_view whitespace = " \t\r\n";
    std::string_view remaining(buffer, size);
    DriverReading<Numbers> numbers;
    while (!remaining.empty()) {
        const size_t start = remaining.find_first_not_of(whitespace);
        if (start == std::string_view::npos) {
            break;
        }
        remaining.remove_prefix(start);
        const std::string_view token = remaining.substr(0, remaining.find_first_of(whitespace));
        uint32_t value = 0;
        const char* end = token.data() + token.size();
        const auto result = std::from_chars(token.data(), end, value);
        if (result.ec != std::errc{} || result.ptr != end || value < minimum) {
            return {{}, EINVAL};
        }
        numbers.value.push_back(value);
        remaining.remove_prefix(token.size());
    }
    if (numbers.value.empty()) {
        return {{}, ENODATA};
    }
    return numbers;
}

DriverReading<uint32_t> ReadLimit(const std::string& path) {
    constexpr uint32_t minimum_frequency = 1;
    const auto numbers = ReadNumbers(path, minimum_frequency);
    if (numbers.error != 0) {
        return {0, numbers.error};
    }
    if (numbers.value.size() != 1) {
        return {0, EINVAL};
    }
    return {numbers.value.front(), 0};
}

DriverReading<Numbers> ReadFrequencies(const std::string& path) {
    constexpr uint32_t minimum_frequency = 1;
    auto frequencies = ReadNumbers(path, minimum_frequency);
    auto& values = frequencies.value;
    std::sort(values.begin(), values.end());
    values.erase(std::unique(values.begin(), values.end()), values.end());
    return frequencies;
}

}  // namespace

DriverReading<std::vector<CpuClockPolicy>> ReadCpuClockPolicies(std::string_view sysfs) {
    const std::string cpufreq = std::string(sysfs) + "/devices/system/cpu/cpufreq";
    const std::unique_ptr<DIR, decltype(&closedir)> directory(opendir(cpufreq.c_str()), closedir);
    if (!directory) {
        return {{}, errno};
    }

    DriverReading<std::vector<CpuClockPolicy>> policies;
    for (;;) {
        errno = 0;
        const dirent* entry = readdir(directory.get());
        if (entry == nullptr) {
            if (errno != 0) {
                return {{}, errno};
            }
            break;
        }
        const std::string_view name(entry->d_name);
        constexpr std::string_view prefix = "policy";
        if (!name.starts_with(prefix)) {
            continue;
        }
        uint32_t id = 0;
        const char* name_end = name.data() + name.size();
        const auto result = std::from_chars(name.data() + prefix.size(), name_end, id);
        if (result.ec != std::errc{} || result.ptr != name_end) {
            continue;
        }
        const std::string policy = cpufreq + "/" + std::string(name);
        policies.value.push_back({
            id,
            ReadNumbers(policy + "/related_cpus", 0),
            ReadFrequencies(policy + "/scaling_available_frequencies"),
            ReadLimit(policy + "/cpuinfo_max_freq"),
            ReadLimit(policy + "/scaling_max_freq"),
        });
    }
    if (policies.value.empty()) {
        return {{}, ENODATA};
    }
    std::sort(policies.value.begin(), policies.value.end(), [](const auto& left, const auto& right) {
        return left.id < right.id;
    });
    return policies;
}

GpuClocks ReadGpuClocks(std::string_view sysfs) {
    const std::string kgsl = std::string(sysfs) + "/class/kgsl/kgsl-3d0";
    return {
        ReadFrequencies(kgsl + "/devfreq/available_frequencies"),
        ReadLimit(kgsl + "/max_gpuclk"),
        ReadLimit(kgsl + "/devfreq/max_freq"),
    };
}

}  // namespace vrx
