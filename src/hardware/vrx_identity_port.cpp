#include "vrx_identity_port.h"

#include "vrx_radio_board.h"
#include <android/log.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/file.h>
#include <unistd.h>

namespace vrx {
namespace {
void log_reply(const char* stage, const uint8_t* data, int length, int result) {
    static constexpr char digits[] = "0123456789abcdef";
    const int count = length > 0 ? length < 40 ? length : 40 : 0;
    char hex[81]{};
    for (int i = 0; i < count; ++i) {
        hex[i * 2] = digits[data[i] >> 4];
        hex[i * 2 + 1] = digits[data[i] & 15];
    }
    __android_log_print(ANDROID_LOG_ERROR, "VrxController",
                        "Nordic %s reply len=%d result=%d hex=%s", stage, length, result, hex);
}

bool property(int dir, const char* name, void* dst, size_t size) {
    const int fd = openat(dir, name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return false;
    size_t used = 0;
    auto* bytes = static_cast<uint8_t*>(dst);
    uint8_t extra;
    while (used <= size) {
        const auto n = used < size ? read(fd, bytes + used, size - used) : read(fd, &extra, 1);
        if (n < 0 && errno == EINTR) continue;
        if (!n) break;
        if (n < 0) { close(fd); return false; }
        used += size_t(n);
    }
    close(fd);
    return used == size;
}

IdentityPort::Open checkDevice(int dir) {
    using Open = IdentityPort::Open;
    char link[256];
    const auto n = readlinkat(dir, "of_node", link, sizeof(link));
    constexpr size_t suffix = sizeof(radio::node) - 1;
    if (n < ssize_t(suffix) || n >= ssize_t(sizeof(link)) ||
        __builtin_memcmp(link + n - suffix, radio::node, suffix)) return Open::wrong_node;

    // Follow only the kernel's of_node link. DT cells are big endian.
    const int node = openat(dir, "of_node", O_DIRECTORY | O_RDONLY | O_CLOEXEC);
    if (node < 0) return Open::wrong_node;
    constexpr char expected[] = "nordic,spicontroller";
    char compatible[sizeof(expected)];
    uint32_t chip, speed, gpio[3];
    const bool valid = property(node, "compatible", compatible, sizeof(compatible)) &&
        !__builtin_memcmp(compatible, expected, sizeof(expected)) &&
        property(node, "reg", &chip, sizeof(chip)) && __builtin_bswap32(chip) == radio::chip &&
        property(node, "spi-max-frequency", &speed, sizeof(speed)) &&
        __builtin_bswap32(speed) == radio::max_hz &&
        property(node, "nordic,irq-gpio", gpio, sizeof(gpio)) && gpio[0] && gpio[0] != UINT32_MAX &&
        __builtin_bswap32(gpio[1]) == radio::irq && __builtin_bswap32(gpio[2]) == radio::flags;
    close(node);
    if (!valid) return Open::invalid_properties;
    struct stat info{};
    if (fstatat(dir, "jsmem", &info, AT_SYMLINK_NOFOLLOW) || !S_ISREG(info.st_mode))
        return Open::missing_memory;
    return Open::ready;
}
}  // namespace

std::unique_ptr<IdentityPort> IdentityPort::openS1154(Open* status) {
    // Both attributes must belong to the device selected by the S1154
    // command library. Do not probe the other overlay with a command.
    const int dir = open(radio::device, O_DIRECTORY | O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (dir < 0) {
        if (status) *status = Open::missing_bus;
        return nullptr;
    }
    const auto result = checkDevice(dir);
    const int fd = result == Open::ready ?
        openat(dir, "jsrequest", O_RDWR | O_CLOEXEC | O_NOFOLLOW) : -1;
    close(dir);
    if (fd < 0) {
        if (status) *status = result == Open::ready ? Open::command_unavailable : result;
        return nullptr;
    }
    // Advisory only: the stock HAL does not take this lock.
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        close(fd);
        if (status) *status = Open::locked;
        return nullptr;
    }
    if (status) *status = Open::ready;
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
    if (length < 0) {
        log_reply("empty-read", previous, length, int(Result::io_error));
        return Result::io_error;
    }
    constexpr char empty[] = "no need to ack\n";
    if (length != sizeof(empty)-1 || __builtin_memcmp(previous, empty, sizeof(empty)-1)) {
        log_reply("empty-slot", previous, length, int(Result::stale_reply));
        return Result::stale_reply;
    }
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
        if (result != kOk) log_reply("drain", reply, bytes, result);
        return result == kOk ? Result::late_discarded : Result::bad_reply;
    }
    VrxIdentityRequest next{};
    const int result = vrx_discover_reply(&owner, request, kFreshReply, reply, bytes, &next);
    if (result == kNoSample) return Result::waiting;
    if (result != kOk) {
        log_reply("discover", reply, bytes, result);
        return Result::bad_reply;
    }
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

IdentityPort::Result IdentityPort::adopt(const VrxReceiver& inventory) {
    if (occupied() || records) return Result::busy;
    VrxDiscovery candidate{};
    candidate.receiver = inventory;
    VrxInventory resolved;
    if (vrx_inventory(&candidate, &resolved) != kOk) return Result::incomplete;
    records = ControllerCatalog::open(candidate);
    if (!records) return Result::incomplete;
    owner = candidate;
    return Result::complete;
}
}  // namespace vrx
