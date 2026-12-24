#pragma once
#include "vrx_controller_catalog.h"

namespace vrx {
// One instance on the receiver control thread. Never poll from an FMQ
// callback. The safety of the untagged ACK slot requires all other users
// (including Nordic_Start and bind/unbind) to be quiescent during a scan.
class IdentityPort final {
public:
    enum class Result {
        waiting, complete, busy, invalid, stale_reply, io_error, bad_reply,
        timed_out, late_discarded, incomplete, retire_previous
    };

    enum class Open { ready, missing_bus, wrong_node, invalid_properties, missing_memory,
                      command_unavailable, locked };
    // The caller must still ensure exclusive access against non-cooperating HALs.
    static std::unique_ptr<IdentityPort> openS1154(Open* status = nullptr);
    ~IdentityPort();
    IdentityPort(const IdentityPort&) = delete;
    IdentityPort& operator=(const IdentityPort&) = delete;

    Result begin(uint32_t mask, uint32_t first, uint64_t now_ns, uint64_t per_query_ns);
    Result poll(uint64_t now_ns);
    // After retire_previous, send disconnect to the old session and retry
    // reconcile without sending another command.
    Result reconcile(unsigned confirmed = 0);
    Result adopt(const VrxReceiver& inventory);
    ControllerCatalog* catalog() const { return records.get(); }
    const VrxReceiver& receiver() const { return owner.receiver; }
    bool occupied() const { return owner.receiver.active != kNoQuery || owner.awaiting_late; }

private:
    friend class NordicSession;
    Result emptySlot();
    Result submit(const char* word);
    explicit IdentityPort(int fd) : descriptor(fd) {}
    Result issue(const VrxIdentityRequest&, uint64_t now_ns);
    Result abandon(Result why);
    int readSlot(uint8_t (&reply)[40]);

    int descriptor;
    uint64_t start = 0;
    uint64_t budget = 0;
    VrxDiscovery owner{};
    std::unique_ptr<ControllerCatalog> records;
};
}  // namespace vrx
