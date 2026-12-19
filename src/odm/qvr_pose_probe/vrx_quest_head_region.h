#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace vrx {

// Quest v74 HEAD_TRACKER shared region. One writer owns publication. Readers
// use the original libheadtracker.oculus.so protocol across process boundaries.
class QuestHeadRegion {
public:
    static constexpr uint32_t size = 0x1698;
    // A complete v74 packet. Coordinate and calibration inputs are supplied by
    // the caller; publishing does not reinterpret a vendor ring record as one.
    using Sample = std::array<std::byte, 0xa0>;

    explicit QuestHeadRegion(std::byte* data) : data_(data) {}

    void InitializeUntracked() {
        std::memset(data_, 0, size);
        const int64_t missing_time = -1;
        const auto initialize_sample = [this, &missing_time](size_t offset) {
            std::memcpy(data_ + offset + 0x60, &missing_time, sizeof(missing_time));
            std::memcpy(data_ + offset + 0x68, &missing_time, sizeof(missing_time));
        };
        initialize_sample(latest_samples);
        initialize_sample(latest_samples + sizeof(Sample));
        for (size_t i = 0; i < history_capacity; ++i) {
            initialize_sample(history_samples + i * sizeof(Sample));
        }
        for (size_t offset : {0x1570u, 0x1588u, 0x1620u, 0x1690u}) {
            std::memcpy(data_ + offset, &missing_time, sizeof(missing_time));
        }
        PublishTrackingState(0);
    }

    void PublishLatest(const Sample& sample) {
        // Begin by reserving the other slot. The second counter makes it
        // visible to the reader only once that slot has been fully copied.
        const uint32_t slot = (Advance(0) + 1) & 1u;
        // The final four bytes are ABI padding, untouched by the latest writer.
        constexpr size_t payload_size = 0x9c;
        std::memcpy(data_ + latest_samples + slot * sizeof(Sample), sample.data(), payload_size);
        Advance(sizeof(uint32_t));
    }

    void PublishHistory(const Sample& sample) {
        // The original history ring uses an odd counter while a slot is busy.
        const uint32_t slot = ((Advance(history_version) >> 1) + 1) % history_capacity;
        std::memcpy(data_ + history_samples + slot * sizeof(Sample), sample.data(), sample.size());
        Advance(history_version);
    }

    void PublishTrackingState(uint32_t state) {
        const uint32_t slot = (Advance(state_version) + 1) & 1u;
        std::memcpy(data_ + state_slots + slot * sizeof(state), &state, sizeof(state));
        Advance(state_version + sizeof(uint32_t));
    }

private:
    uint32_t Advance(size_t offset) {
        return __atomic_fetch_add(reinterpret_cast<uint32_t*>(data_ + offset), 1, __ATOMIC_ACQ_REL);
    }

    static constexpr size_t latest_samples = 0x8;
    static constexpr size_t history_version = 0x148;
    static constexpr size_t history_samples = 0x14c;
    static constexpr uint32_t history_capacity = 32;
    static constexpr size_t state_version = 0x15a0;
    static constexpr size_t state_slots = 0x15a8;
    static_assert(latest_samples + 2 * sizeof(Sample) == history_version);
    static_assert(history_samples == history_version + sizeof(uint32_t));
    static_assert(history_samples + history_capacity * sizeof(Sample) == 0x154c);

    std::byte* data_;
};

}  // namespace vrx
