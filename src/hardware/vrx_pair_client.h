#pragma once
#include <hwbinder/IBinder.h>

namespace android::hidl::manager::V1_0 {
struct IServiceManager;
}

namespace vendor::oculus::hardware::sensors::V1_0 {
struct IControllerManagementClient;
}

namespace vrx::pairing {
using android::sp;
using android::status_t;
using android::hardware::IBinder;
using Client = sp<::vendor::oculus::hardware::sensors::V1_0::IControllerManagementClient>;

inline constexpr char kService[] = "vendor.vrx.hardware.controller@1.0::IPairing";
inline constexpr char kInstance[] = "default";
inline constexpr char kTicket[] = "vrx.controller.pairing.action.v1";
// Private transactions on our IPairing binder and per-operation tickets.
enum Code : uint32_t {
    kPair = 0x565201, kForget = 0x565202, kCollect = 0x565203, kCancel = 0x565204,
    kRadioState = 0x565205
};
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
sp<IBinder> findService();
sp<IBinder> findService(android::hidl::manager::V1_0::IServiceManager& manager);
status_t radioState(const sp<IBinder>& channel, Slot slot, RadioState& state);
status_t submit(const sp<IBinder>& channel, const Request& request, sp<IBinder>& ticket);
status_t forget(const sp<IBinder>& channel, Slot slot,
                uint64_t expected, sp<IBinder>& ticket);
status_t collect(const sp<IBinder>& ticket, Result& result, Client& client);
status_t cancel(const sp<IBinder>& ticket);
// Local to CMS. Pass only a scan ticket returned by submit(), never an
// unpair ticket. The stock wrapper owns this client for one scan loop.
Client scanClient(const sp<IBinder>& ticket);
// Platform library only. Returns the stock management object owned by ControllerGlue.
void* openScan(const sp<IBinder>& channel, const unsigned char* filter, int64_t ms);
}  // namespace vrx::pairing
