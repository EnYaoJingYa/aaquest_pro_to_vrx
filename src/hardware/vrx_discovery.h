#pragma once
#include "vrx_observation.h"

// Single owner of the board's destructive jsrequest reply slot. No commands
// for changing pairing state, firmware, transmit power or the controller LEDs.
struct VrxDiscovery {
    VrxReceiver receiver;
    uint32_t first;
    uint32_t awaiting_late;
};

struct VrxIdentityRequest {
    uint64_t request;
    VrxQuery query;
    char text[12];  // S1154 hexadecimal request including newline, NUL for local use
};

// A complete snapshot can contain zero, one or two records. If either side
// is unknown, use only the individually resolved hands for state updates;
// never publish an incomplete snapshot as the paired-controller list.
struct VrxInventory {
    uint32_t resolved_mask;
    uint32_t count;
    VrxPairedControllerInfo records[2];
};

extern "C" {
int vrx_discover(VrxDiscovery* owner, uint32_t mask, uint32_t first, VrxIdentityRequest* next);
// kNoSample leaves the same request pending. Re-read without resending.
// On expiration the transport must report kQueryFailed for that request.
int vrx_discover_reply(VrxDiscovery* owner, uint64_t request, VrxReadback source,
                       const uint8_t* reply, uint32_t size, VrxIdentityRequest* next);
int vrx_discover_drain(VrxDiscovery* owner, uint64_t request, const uint8_t* reply, uint32_t size);
int vrx_inventory(const VrxDiscovery* owner, VrxInventory* out);
}
