#include "vrx_observation.h"

namespace {
// S1154 Shadowcreator Nordic_Get_Memory. Two 32-bit write indices precede
// two 1000 x 256 byte rings. These are not the raw 26-byte SPI packets.
constexpr uint32_t kEntries = 1000;
constexpr uint32_t kChannels = 2;
constexpr uint32_t kStride = 256;
constexpr uint32_t kHeader = kChannels * sizeof(uint32_t);
constexpr uint32_t kBytes = kHeader + kChannels * kEntries * kStride;
static_assert(kBytes == kVrxNordicBytes);
constexpr uint32_t kEmpty = UINT32_MAX;

bool valid(const void* base, uint64_t bytes, uint64_t session, uint32_t channel) {
    return base && !(reinterpret_cast<uintptr_t>(base) & 7u) && bytes >= kBytes &&
           session && channel < kChannels;
}

uint32_t head(const void* base, uint32_t channel) {
    return __atomic_load_n(static_cast<const uint32_t*>(base) + channel, __ATOMIC_ACQUIRE);
}

const uint8_t* entry(const void* base, uint32_t channel, uint32_t index) {
    return static_cast<const uint8_t*>(base) + kHeader + (channel * kEntries + index) * kStride;
}

uint64_t tick(const uint8_t* p) {
    return __atomic_load_n(reinterpret_cast<const uint64_t*>(p + 0x28), __ATOMIC_ACQUIRE);
}

uint32_t word(const uint8_t* p) {
    return __atomic_load_n(reinterpret_cast<const uint32_t*>(p), __ATOMIC_RELAXED);
}

float read_axis(const uint8_t* p) {
    return __builtin_bit_cast(float, word(p));
}
// The S1154 IRQ takes ktime_get_with_offset(TK_OFFS_BOOT). Measure the
// difference to the headset clock rather than estimating it from arrival time.
int calibrate(VrxNordicCursor& cursor, const VrxReceiverClock* clock) {
    if (!clock || !clock->before_ns || clock->after_ns < clock->before_ns ||
        clock->boot_ns < clock->before_ns || clock->boot_ns < cursor.last_boot_ns)
        return kClockRange;
    // Same maximum sampling interval as the head IMU clock anchor.
    if (clock->after_ns - clock->before_ns > 50000) return kBusy;
    const auto low = clock->boot_ns > clock->after_ns ? clock->boot_ns - clock->after_ns : 0;
    const auto high = clock->boot_ns - clock->before_ns;
    if (!cursor.start_boot_ns) {
        cursor.start_boot_ns = clock->boot_ns;
        cursor.lower_ns = low;
        cursor.upper_ns = high;
        // Keep this fixed until stop, so varying syscall times do not add jitter.
        cursor.offset_ns = low + (high - low) / 2;
    } else {
        if (low > cursor.upper_ns || high < cursor.lower_ns) return kClockRange;
        if (low > cursor.lower_ns) cursor.lower_ns = low;
        if (high < cursor.upper_ns) cursor.upper_ns = high;
    }
    cursor.last_boot_ns = clock->boot_ns;
    return kOk;
}
}  // namespace

VrxSide vrx_nordic_side(uint32_t channel) {
    // S1154 publishes the first ring alongside last_left_data_time, the
    // second alongside last_right_data_time. ivctrl.yaml has the reverse order.
    return channel == 0 ? kLeft : channel == 1 ? kRight : kNoSide;
}

int vrx_open_nordic(const void* mapping, uint64_t bytes, uint64_t session, uint32_t channel,
                    VrxNordicCursor* cursor, const VrxReceiverClock* clock) {
    if (!cursor || !valid(mapping, bytes, session, channel)) return kBadArgument;
    const uint32_t start = head(mapping, channel);
    if (start != kEmpty && start >= kEntries) return kMalformedSample;
    const uint64_t baseline = start == kEmpty ? 0 : tick(entry(mapping, channel, start));
    if (start != head(mapping, channel)) return kBusy;
    VrxNordicCursor fresh{};
    fresh.session = session;
    fresh.last_tick = baseline;
    fresh.channel = channel;
    fresh.index = start;
    const int result = calibrate(fresh, clock);
    if (result != kOk) return result;
    *cursor = fresh;
    return kOk;
}

int vrx_next_nordic(const void* mapping, uint64_t bytes, uint64_t session, VrxNordicCursor* cursor,
                    VrxNordicObservation* out, const VrxReceiverClock* clock) {
    if (!out) return kBadArgument;
    *out = {};
    if (!cursor || !valid(mapping, bytes, session, cursor->channel)) return kBadArgument;
    if (session != cursor->session || !cursor->start_boot_ns) return kOldSession;
    const int status = calibrate(*cursor, clock);
    if (status != kOk) return status;
    const uint32_t channel = cursor->channel, previous = cursor->index;
    const uint32_t latest = head(mapping, channel);
    if (latest == kEmpty) return previous == kEmpty ? kNoSample : kOldSession;
    if (latest >= kEntries || (previous != kEmpty && previous >= kEntries)) return kMalformedSample;
    // Producer state can wrap back to the same index. Do not treat a lapped
    // reader as up-to-date, or splice the surviving samples across the gap.
    const auto* checkpoint = previous == kEmpty ? nullptr : entry(mapping, channel, previous);
    if (checkpoint && tick(checkpoint) != cursor->last_tick) return kOverrun;
    if (latest == previous) return kNoSample;
    const uint32_t index = previous == kEmpty ? 0 : (previous + 1) % kEntries;
    const auto* p = entry(mapping, channel, index);
    VrxNordicObservation sample{};
    sample.receiver_ns = tick(p);
    if (!sample.receiver_ns || sample.receiver_ns <= cursor->last_tick) return kStaleInput;
    // The HAL has already applied its per-packet coefficients. Skip the first
    // quaternion (0x00..0x0f); the Quest solver only needs inertial samples.
    for (unsigned i = 0; i < 3; ++i) {
        sample.gyro[i] = read_axis(p + 0x10 + i*4);
        sample.accel[i] = read_axis(p + 0x1c + i*4);
        if (!__builtin_isfinite(sample.gyro[i]) || !__builtin_isfinite(sample.accel[i]))
            return kMalformedSample;
    }
    // S1154 updateEvent loads from the mapping base + index * 256.
    // Here p already excludes the two 32-bit write indices.
    sample.buttons = word(p + 0x30);
    sample.touches = word(p + 0x74);
    sample.battery = __atomic_load_n(p + 0x78, __ATOMIC_RELAXED);
    constexpr unsigned offsets[] = {0x34, 0x38, 0x54, 0x58};
    for (unsigned i = 0; i < 4; ++i) {
        sample.analog[i] = read_axis(p + offsets[i]);
        if (!__builtin_isfinite(sample.analog[i])) return kMalformedSample;
    }
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (sample.receiver_ns != tick(p) || (checkpoint && tick(checkpoint) != cursor->last_tick))
        return kOverrun;
    if (head(mapping, channel) == kEmpty) return kOldSession;
    // A packet may have arrived after this batch's anchor. Leave it in
    // the queue until a newer bracket is available. Low 8 bits are from
    // the radio packet, not the kernel timestamp.
    if ((sample.receiver_ns & ~uint64_t(255)) > clock->boot_ns) return kBusy;
    cursor->index = index;
    cursor->last_tick = sample.receiver_ns;
    // A just-opened cursor can receive an older packet buffered in SPI.
    // Advance past it, but never start a new session with pre-wake IMU.
    if ((sample.receiver_ns & ~uint64_t(255)) <= cursor->start_boot_ns) return kBeforeStart;
    sample.receiver_ns -= cursor->offset_ns;
    *out = sample;
    return kOk;
}
