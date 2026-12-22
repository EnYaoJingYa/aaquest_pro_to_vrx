#include "vrx_queue_signal.h"
#include <cutils/ashmem.h>
#include <log/log_safetynet.h>
#include <climits>
#include <linux/futex.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

namespace android::hardware::details {
// VNDK 30 uses the logging function directly. Platform 31's queue template
// references this forwarding function when a grantor is misaligned.
void errorWriteLog(int tag, const char* message) {
    android_errorWriteLog(tag, message);
}
}

namespace vrx {
using android::hardware::EventFlag;

bool QueueSignal::valid(const FmqConfig& config) {
    const auto* handle = config.event_handle.getNativeHandle();
    return handle && handle->numFds > 0 && handle->data[0] >= 0 && config.write_notification;
}

bool QueueSignal::attach(const FmqConfig& config) {
    if (word || !valid(config)) return false;
    const int fd = config.event_handle.getNativeHandle()->data[0];
    struct stat st{};
    if (fstat(fd, &st)) return false;
    const auto bytes = S_ISCHR(st.st_mode) ? ashmem_get_size_region(fd) : st.st_size;
    if (bytes < static_cast<off_t>(sizeof(uint32_t))) return false;
    void* ptr = mmap(nullptr, sizeof(uint32_t), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (ptr == MAP_FAILED) return false;
    word = static_cast<std::atomic<uint32_t>*>(ptr);
    if (EventFlag::createEventFlag(word, &flag) || !flag) return false;
    // v74 clients wake read_notification after consuming a record.
    mask = config.write_notification;
    return true;
}

QueueSignal::~QueueSignal() {
    if (flag) EventFlag::deleteEventFlag(&flag);
    if (word) munmap(word, sizeof(uint32_t));
}

bool QueueSignal::published() {
    if (!flag) return false;
    if (pending) word->fetch_or(mask, std::memory_order_release);
    else pending = flag->wake(mask) != 0;
    return retry();
}

bool QueueSignal::retry() {
    if (!pending) return true;
    // VNDK 30 wake() ORs the bit before FUTEX_WAKE_BITSET. A second wake()
    // skips the syscall if the bit remains set. Never clear a consumer's bit.
    if (!(word->load(std::memory_order_acquire) & mask) ||
        syscall(SYS_futex, word, FUTEX_WAKE_BITSET, INT_MAX, nullptr, nullptr, mask) >= 0)
        pending = false;
    return !pending;
}
}  // namespace vrx
