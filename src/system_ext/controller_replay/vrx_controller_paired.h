#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <cerrno>

namespace vrx {

// Flat v74 HIDL PairedControllerInfo. CMS treats zero capability bits as absent.
struct MetaPairedController {
    uint32_t type = 10;  // v74 UNKNOWN. VRX controllers are head-tracked.
    uint32_t reserved_04 = 0;
    uint64_t address = 0;
    uint8_t connected = 0;
    uint8_t status_11 = 0;
    uint8_t status_12 = 0;
    uint8_t reserved_13 = 0;
    float battery_percent = 0;
    std::array<char, 16> serial{};
    std::array<char, 64> firmware{};
    std::array<char, 64> model{};
    std::array<char, 64> hardware_revision{};
    std::array<char, 64> other_version{};
    uint32_t capabilities = 0;
    std::array<uint8_t, 480> capabilities_data{};
    uint32_t extended_state = 0;
};
static_assert(sizeof(MetaPairedController) == 0x310);
static_assert(offsetof(MetaPairedController, address) == 8);
static_assert(offsetof(MetaPairedController, connected) == 0x10);
static_assert(offsetof(MetaPairedController, battery_percent) == 0x14);
static_assert(offsetof(MetaPairedController, serial) == 0x18);
static_assert(offsetof(MetaPairedController, model) == 0x68);
static_assert(offsetof(MetaPairedController, capabilities) == 0x128);

struct MetaPairedControllers {
    std::array<MetaPairedController, 2> controllers{};
    size_t size = 0;
    // Local metadata only. A missing record is not evidence of removal when
    // any part of this hand's Nordic query failed.
    std::array<int, 2> errors{};
    std::array<bool, 2> address_unavailable{};
};

int ReadControllerObservations(MetaPairedControllers& output);
int ReadMetaPairedControllers(MetaPairedControllers& output);

// CMS enumerates known addresses once. Its onStateChange ignores unknown
// addresses. Retry the whole list, never combine records across attempts.
// Two seconds of backoff at most, excluding native HAL transaction time.
template<class Read, class Pause>
int AwaitPairedControllers(MetaPairedControllers& output, Read read, Pause pause) {
    constexpr int delays_ms[] = {200, 600, 1200};
    for (size_t attempt = 0;; ++attempt) {
        MetaPairedControllers fresh;
        const int status = read(fresh);
        if (!status) {
            output = fresh;
            return 0;
        }
        if (attempt == 3 || (status != -EAGAIN && status != -ENODATA &&
                            status != -ENODEV && status != -EPIPE)) return status;
        if (!pause(delays_ms[attempt])) return status;
    }
}

}  // namespace vrx
