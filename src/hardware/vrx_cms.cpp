#include "vrx_pair_client.h"
#include "vrx_management.h"
#include <cstring>
#include <new>

namespace vrx::pairing {
namespace {
// The pinned RemoteService constructs an ARM64 libc++ string at +24.
// A nonempty serial is an unsupported filter. Never follow its data
// pointer, convert it to a side-only search or retain any caller memory.
template<class T>
T field(const unsigned char* bytes, size_t offset) {
    T value;
    std::memcpy(&value, bytes + offset, sizeof(value));
    return value;
}

}  // namespace

// The stock factory allocates 24 bytes and passes a not_null<sp<...>>
// indirectly to C1. The original virtual deleting destructor owns it.
void construct(void*, Client*) asm(
    "_ZN3OVR7Sensors11HidlWrapper26ControllerManagementClientC1EN3gsl8not_null"
    "IN7android2spIN6vendor6oculus8hardware7sensors4V1_027IControllerManagementClientEEEEE");

void* openScan(const sp<IBinder>& channel, const unsigned char* filter, int64_t ms) {
    static_assert(sizeof(Client) == 8);
    if (!channel || !filter || ms <= 0 || ms > INT32_MAX) return nullptr;
    const auto serial = filter[24] & 1 ? field<uint64_t>(filter, 32) : uint64_t(filter[24] >> 1);
    const Request request{Slot(field<int32_t>(filter, 8)), field<int32_t>(filter, 48),
                          field<int64_t>(filter, 16), serial, ms};
    if ((request.slot != Slot::right && request.slot != Slot::left) ||
        (request.model != -1 && request.model != 1) || request.address != -1 || serial) return nullptr;
    RadioState state;
    if (radioState(channel, request.slot, state) || state.link != Link::unbound) return nullptr;
    sp<IBinder> ticket;
    if (submit(channel, request, ticket)) return nullptr;
    auto scan = scanClient(ticket);
    void* object = ::operator new(24, std::nothrow);
    if (!object) {
        cancel(ticket);
        return nullptr;
    }
    construct(object, &scan);
    return object;
}

extern "C" void* vrx_open_scan_v74(const unsigned char* filter, int64_t ms) noexcept {
    return openScan(findService(), filter, ms);
}
}  // namespace vrx::pairing
