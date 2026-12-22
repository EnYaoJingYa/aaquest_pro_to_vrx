#pragma once
#include <hwbinder/IBinder.h>

namespace vendor::oculus::hardware::sensors::V1_0 {
struct IControllerManagementClient;
}

namespace vrx::pairing {
using android::sp;
using android::status_t;
using android::hardware::IBinder;
using Client = sp<::vendor::oculus::hardware::sensors::V1_0::IControllerManagementClient>;

inline constexpr char kService[] = "vrx.controller.pairing.v1";
inline constexpr char kTicket[] = "vrx.controller.pairing.action.v1";
enum Code : uint32_t { kPair = 1, kForget = 2, kCollect = 3, kCancel = 4, kRadioState = 5 };
enum class Result : int32_t {
    waiting = 0, paired = 1, wake = 2, forgotten = 3, cancelled = 4, timed_out = 5,
    changed = 6, invalid = 7, busy = 8, stale = 9, no_inventory = 10, io_error = 11, bad_reply = 12
};

// CMS slots are the opposite of S1154 channels. An unspecified slot
// cannot open a receiver window. Never use an address as a side index.
enum class Slot : int32_t { right = 0, left = 1 };
// This describes radio availability only. Quest decides pose validity.
// A zero address is never enough evidence to display a pairing prompt.
enum class Link : int32_t { unknown, unbound, offline, online };
struct RadioState {
    Link link = Link::unknown;
    uint64_t address = 0;
    int32_t battery_percent = -1;
};

struct Request {
    Slot slot = Slot(-1);
    int32_t model = -1;
    int64_t address = -1;
    uint64_t serial_bytes = 0;
    int64_t timeout_ms = 0;
};

// Client side. Retain the returned ticket while polling. Dropping it before
// collection abandons the action. A successful collection transfers one
// v74 management client to the stock wrapper.
status_t radioState(const sp<IBinder>& channel, Slot slot, RadioState& state);
status_t submit(const sp<IBinder>& channel, const Request& request, sp<IBinder>& ticket);
status_t forget(const sp<IBinder>& channel, Slot slot,
                uint64_t expected, sp<IBinder>& ticket);
status_t collect(const sp<IBinder>& ticket, Result& result, Client& client);
status_t cancel(const sp<IBinder>& ticket);
}  // namespace vrx::pairing
