#include "vrx_management.h"
#include <time.h>

namespace vrx {
bool ManagementWindow::begin(uint64_t token, uint64_t now, uint64_t removal, uint64_t duration) {
    std::lock_guard guard(lock);
    // Polling may finish before the stock client asks for its receipt.
    if (token && operation && !disposed && !consumed && (now < started || now - started < window))
        return false;
    window = duration;
    operation = token;
    started = now;
    completed = 0;
    target = removal;
    candidate = {};
    claimed = disposed = scanned = consumed = false;
    return true;
}

void ManagementWindow::clear() {
    begin(0, 0, 0, 0);
}

bool ManagementWindow::attached() {
    std::lock_guard guard(lock);
    return claimed && !disposed;
}

void ManagementWindow::publish(const VrxPairedControllerInfo& hand, uint64_t now) {
    std::lock_guard guard(lock);
    if (!operation || disposed || target || !hand.controller_id || !now) return;
    // This candidate exists only between a fresh two-pass S1154 binding
    // and its CMS acknowledgement. Never enumerate the remembered list.
    candidate = {};
    candidate.type = hand.type;
    candidate.address.value = hand.controller_id;
    __builtin_memcpy(candidate.serial, hand.serial, sizeof(candidate.serial));
    candidate.capabilities = hand.capabilities;
    // No SyncBoss DM status is signalled by Lenovo firmware. The opaque
    // extension is absent (zero), not a measured radio value.
    completed = now;
}

void ManagementWindow::removed(uint64_t now) {
    std::lock_guard guard(lock);
    if (operation && target && !disposed) completed = now;
}

bool ManagementWindow::current(uint64_t token) const {
    return token && token == operation && claimed && !disposed && !consumed;
}

bool ManagementWindow::expired() const {
    timespec time{};
    if (clock_gettime(CLOCK_MONOTONIC, &time) != 0 || time.tv_sec < 0) return true;
    const uint64_t now = uint64_t(time.tv_sec) * 1'000'000'000 + time.tv_nsec;
    return now < started || now < completed || now - started >= window;
}

bool ManagementWindow::reserved() {
    std::lock_guard guard(lock);
    return operation && !disposed && !consumed && !expired();
}

bool ManagementWindow::claim(uint64_t token) {
    std::lock_guard guard(lock);
    if (!token || operation != token || claimed || expired()) return false;
    claimed = true;
    return true;
}

ManagementWindow::Status ManagementWindow::available(uint64_t token) {
    std::lock_guard guard(lock);
    if (!current(token) || !completed) return Status::error;
    return expired() ? Status::timeout : Status::success;
}

bool ManagementWindow::scan(uint64_t token, Candidate& record) {
    std::lock_guard guard(lock);
    record = {};
    if (!current(token) || target || !completed || expired()) return false;
    record = candidate;
    scanned = true;
    return true;
}

ManagementWindow::Status ManagementWindow::confirm(uint64_t token, uint64_t address, bool remove) {
    std::lock_guard guard(lock);
    if (!current(token) || !address || remove != bool(target)) return Status::error;
    if (expired()) return Status::timeout;
    if (!completed || (remove ? address != target : !scanned || address != candidate.address.value))
        return Status::error;
    consumed = true;
    candidate = {};
    return Status::success;
}

void ManagementWindow::dispose(uint64_t token) {
    std::lock_guard guard(lock);
    if (!current(token)) return;
    disposed = true;
    candidate = {};
}
}  // namespace vrx
