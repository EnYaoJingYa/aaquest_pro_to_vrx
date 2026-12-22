#include "vrx_identity_port.h"

#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

namespace vrx {
std::unique_ptr<IdentityPort> IdentityPort::openS1154() {
    // Pinned libnordic_command.so uses this controller for BOTH jsmem and
    // jsrequest. Do not mix another DT overlay's replies with its data.
    constexpr auto path = "/sys/devices/platform/soc/88c000.spi/spi_master/spi0/spi0.0/jsrequest";
    const int fd = open(path, O_RDWR | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return nullptr;
    // Advisory only: protects against a second cooperating instance. The
    // stock HAL does not take this lock, so the caller still owns sequencing.
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        close(fd);
        return nullptr;
    }
    return std::unique_ptr<IdentityPort>(new IdentityPort(fd));
}

IdentityPort::~IdentityPort() {
    close(descriptor);
}

int IdentityPort::readSlot(uint8_t (&reply)[40]) {
    if (lseek(descriptor, 0, SEEK_SET) != 0) return -1;
    // One destructive show() per read. Never concatenate replies.
    const auto bytes = read(descriptor, reply, sizeof(reply));
    return bytes > 0 && bytes < ssize_t(sizeof(reply)) ? int(bytes) : -1;
}

IdentityPort::Result IdentityPort::begin(uint32_t mask, uint32_t first, uint64_t now, uint64_t timeout) {
    if (occupied()) return Result::busy;
    if (!timeout || !mask || mask > 3 || first > 1) return Result::invalid;
    const auto check = emptySlot();
    if (check != Result::complete) return check;
    VrxIdentityRequest next{};
    if (vrx_discover(&owner, mask, first, &next) != kOk) return Result::invalid;
    budget = timeout;
    return issue(next, now);
}

IdentityPort::Result IdentityPort::emptySlot() {
    // Reject leftovers before assigning a new sequence. An empty slot is
    // not proof that some other issuer has no command in flight.
    uint8_t previous[40];
    int length = readSlot(previous);
    if (length < 0) return Result::io_error;
    constexpr char empty[] = "no need to ack\n";
    if (length != sizeof(empty)-1 || __builtin_memcmp(previous, empty, sizeof(empty)-1))
        return Result::stale_reply;
    return Result::complete;
}

IdentityPort::Result IdentityPort::abandon(Result why) {
    VrxIdentityRequest ignored{};
    vrx_discover_reply(&owner, owner.receiver.request, kQueryFailed, nullptr, 0, &ignored);
    return why;
}

IdentityPort::Result IdentityPort::issue(const VrxIdentityRequest& next, uint64_t now) {
    // The targeted identity has been invalidated. Stop accepting samples
    // from that side before submitting a request, even on write failure.
    if (records) records->reconcile(owner);
    start = now;
    const auto result = submit(next.text);
    return result == Result::waiting ? result : abandon(result);
}

IdentityPort::Result IdentityPort::submit(const char* word) {
    // A short write has an uncertain outcome. Never write the suffix or
    // reissue the request against an outstanding ACK.
    if (lseek(descriptor, 0, SEEK_SET) != 0 || write(descriptor, word, 9) != 9)
        return Result::io_error;
    return Result::waiting;
}

IdentityPort::Result IdentityPort::poll(uint64_t now) {
    if (!occupied()) return Result::invalid;
    const bool drain = owner.awaiting_late;
    if (!drain && (now < start || now - start >= budget))
        return abandon(Result::timed_out);
    uint8_t reply[40];
    const int bytes = readSlot(reply);
    if (bytes < 0) return drain ? Result::io_error : abandon(Result::io_error);
    const auto request = owner.receiver.request;
    if (drain) {
        const int result = vrx_discover_drain(&owner, request, reply, bytes);
        if (result == kNoSample) return Result::waiting;
        return result == kOk ? Result::late_discarded : Result::bad_reply;
    }
    VrxIdentityRequest next{};
    const int result = vrx_discover_reply(&owner, request, kFreshReply, reply, bytes, &next);
    if (result == kNoSample) return Result::waiting;
    if (result != kOk) return Result::bad_reply;
    if (next.request) return issue(next, now);
    return reconcile();
}

IdentityPort::Result IdentityPort::reconcile(unsigned confirmed) {
    if (occupied()) return Result::busy;
    if (!records) {
        records = ControllerCatalog::open(owner);
        return records ? Result::complete : Result::incomplete;
    }
    const int status = records->reconcile(owner, confirmed);
    if (status == kBusy) return Result::retire_previous;
    return status == kOk ? Result::complete : Result::incomplete;
}
}  // namespace vrx
