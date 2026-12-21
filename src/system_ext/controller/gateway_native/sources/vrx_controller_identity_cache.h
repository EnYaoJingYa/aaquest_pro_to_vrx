#pragma once

#include "vrx_controller_paired.h"

#include <array>
#include <cerrno>
#include <cstddef>
#include <cstdint>

namespace vrx {

// Persisted only after Nordic returned a complete, internally consistent
// identity for a bound slot. The cache carries no pairing or trust state.
struct CachedControllerIdentity {
    bool valid = false;
    uint64_t address = 0;
    std::array<char, 16> serial{};
    uint8_t battery_percent = 0;
};

struct ControllerIdentityCache {
    std::array<CachedControllerIdentity, 2> hands{};
};

inline constexpr uint32_t kIdentityCacheMagic = 0x49525856u;  // "VRXI"
inline constexpr uint16_t kIdentityCacheVersion = 1;
inline constexpr size_t kIdentityCacheEntryBytes = 32;
inline constexpr size_t kIdentityCachePayloadBytes = kIdentityCacheEntryBytes * 2;
inline constexpr size_t kIdentityCacheHeaderBytes = 8;
inline constexpr size_t kIdentityCacheChecksumBytes = 8;
inline constexpr size_t kIdentityCacheWireBytes =
    kIdentityCacheHeaderBytes + kIdentityCachePayloadBytes + kIdentityCacheChecksumBytes;

inline uint64_t IdentityCacheChecksum(const uint8_t* data, size_t size) {
    uint64_t hash = 1469598103934665603ULL;
    for (size_t index = 0; index < size; ++index) {
        hash ^= data[index];
        hash *= 1099511628211ULL;
    }
    return hash;
}

inline void PutLittle16(uint8_t* output, uint16_t value) {
    output[0] = static_cast<uint8_t>(value);
    output[1] = static_cast<uint8_t>(value >> 8);
}

inline void PutLittle32(uint8_t* output, uint32_t value) {
    for (size_t index = 0; index < 4; ++index)
        output[index] = static_cast<uint8_t>(value >> (index * 8));
}

inline void PutLittle64(uint8_t* output, uint64_t value) {
    for (size_t index = 0; index < 8; ++index)
        output[index] = static_cast<uint8_t>(value >> (index * 8));
}

inline uint16_t GetLittle16(const uint8_t* input) {
    return static_cast<uint16_t>(input[0]) |
           static_cast<uint16_t>(static_cast<uint16_t>(input[1]) << 8);
}

inline uint32_t GetLittle32(const uint8_t* input) {
    uint32_t value = 0;
    for (size_t index = 0; index < 4; ++index)
        value |= static_cast<uint32_t>(input[index]) << (index * 8);
    return value;
}

inline uint64_t GetLittle64(const uint8_t* input) {
    uint64_t value = 0;
    for (size_t index = 0; index < 8; ++index)
        value |= static_cast<uint64_t>(input[index]) << (index * 8);
    return value;
}

inline int EncodeControllerIdentityCache(const ControllerIdentityCache& cache,
        std::array<uint8_t, kIdentityCacheWireBytes>& wire) {
    wire.fill(0);
    PutLittle32(wire.data(), kIdentityCacheMagic);
    PutLittle16(wire.data() + 4, kIdentityCacheVersion);
    PutLittle16(wire.data() + 6, static_cast<uint16_t>(kIdentityCachePayloadBytes));
    for (size_t hand = 0; hand < cache.hands.size(); ++hand) {
        const auto& entry = cache.hands[hand];
        if (entry.valid) {
            if (!entry.address || entry.address >= 0xffffffffffffULL ||
                    entry.battery_percent > 100 || !entry.serial[0] || entry.serial[15])
                return -EINVAL;
        }
        auto* output = wire.data() + kIdentityCacheHeaderBytes +
                       hand * kIdentityCacheEntryBytes;
        output[0] = entry.valid ? 1 : 0;
        output[1] = entry.valid ? entry.battery_percent : 0;
        PutLittle64(output + 8, entry.valid ? entry.address : 0);
        if (entry.valid) {
            for (size_t index = 0; index < entry.serial.size(); ++index)
                output[16 + index] = static_cast<uint8_t>(entry.serial[index]);
        }
    }
    const auto checksum = IdentityCacheChecksum(
        wire.data(), kIdentityCacheHeaderBytes + kIdentityCachePayloadBytes);
    PutLittle64(wire.data() + kIdentityCacheHeaderBytes + kIdentityCachePayloadBytes,
                checksum);
    return 0;
}

inline int DecodeControllerIdentityCache(const uint8_t* wire, size_t size,
        ControllerIdentityCache& cache) {
    cache = {};
    if (!wire || size != kIdentityCacheWireBytes) return -EPROTO;
    if (GetLittle32(wire) != kIdentityCacheMagic ||
            GetLittle16(wire + 4) != kIdentityCacheVersion ||
            GetLittle16(wire + 6) != kIdentityCachePayloadBytes)
        return -EPROTO;
    const auto expected = IdentityCacheChecksum(
        wire, kIdentityCacheHeaderBytes + kIdentityCachePayloadBytes);
    if (GetLittle64(wire + kIdentityCacheHeaderBytes + kIdentityCachePayloadBytes) != expected)
        return -EPROTO;
    for (size_t hand = 0; hand < cache.hands.size(); ++hand) {
        const auto* input = wire + kIdentityCacheHeaderBytes +
                            hand * kIdentityCacheEntryBytes;
        if (input[0] > 1) return -EPROTO;
        for (size_t reserved = 2; reserved < 8; ++reserved)
            if (input[reserved]) return -EPROTO;
        if (!input[0]) {
            for (size_t index = 0; index < kIdentityCacheEntryBytes; ++index)
                if (input[index]) return -EPROTO;
            continue;
        }
        auto& entry = cache.hands[hand];
        entry.valid = true;
        entry.battery_percent = input[1];
        entry.address = GetLittle64(input + 8);
        if (entry.battery_percent > 100 || !entry.address ||
                entry.address >= 0xffffffffffffULL)
            return cache = {}, -EPROTO;
        bool terminated = false;
        for (size_t index = 0; index < entry.serial.size(); ++index) {
            const char value = static_cast<char>(input[16 + index]);
            if (terminated) {
                if (value) return cache = {}, -EPROTO;
            } else if (!value) {
                terminated = true;
            } else if (value < '!' || value > '~') {
                return cache = {}, -EPROTO;
            }
            entry.serial[index] = value;
        }
        if (!terminated || !entry.serial[0]) return cache = {}, -EPROTO;
    }
    return 0;
}

inline MetaPairedController CachedPairedController(size_t hand,
        const CachedControllerIdentity& identity) {
    MetaPairedController record{};
    record.type = 1;
    record.address = identity.address;
    record.connected = 0;
    record.battery_percent = static_cast<float>(identity.battery_percent);
    record.serial = identity.serial;
    constexpr char model[] = "Lenovo VRX";
    for (size_t index = 0; index < sizeof(model); ++index)
        record.model[index] = model[index];
    record.capabilities = (1u << 9) | (hand == 0 ? 0x60u : 0x50u);
    return record;
}

// Combine live identities from this boot with the last complete identities
// observed for bound but currently sleeping slots. Live records always win.
inline int MergeCachedControllerIdentities(const MetaPairedControllers& observed,
        const ControllerIdentityCache& cache, MetaPairedControllers& output) {
    MetaPairedControllers merged;
    merged.size = 0;
    merged.errors = observed.errors;
    merged.address_unavailable = observed.address_unavailable;
    merged.disconnected = observed.disconnected;
    merged.bound = observed.bound;
    merged.rebound = observed.rebound;
    merged.identities = observed.identities;
    merged.cached = {};

    std::array<MetaPairedController, 2> by_hand{};
    std::array<bool, 2> present{};
    for (size_t index = 0; index < observed.size; ++index) {
        const auto& record = observed.controllers[index];
        const int hand = PairedControllerHand(record);
        if (hand < 0 || present[hand]) return -EPROTO;
        by_hand[hand] = record;
        present[hand] = true;
    }
    for (size_t hand = 0; hand < present.size(); ++hand) {
        if (present[hand]) continue;
        if (!observed.bound[hand] || observed.rebound[hand] || !cache.hands[hand].valid) continue;
        // A new controller may already have a MAC/serial while its battery
        // is pending. Never enumerate the old occupant under that identity.
        const auto& live = observed.identities[hand];
        if (live.address && (live.address != cache.hands[hand].address ||
                            live.serial != cache.hands[hand].serial)) continue;
        by_hand[hand] = CachedPairedController(hand, cache.hands[hand]);
        present[hand] = true;
        merged.cached[hand] = true;
    }
    for (size_t hand = 0; hand < present.size(); ++hand) {
        if (present[hand]) merged.controllers[merged.size++] = by_hand[hand];
    }
    output = merged;
    return 0;
}

// Update the cache from a complete observation. A sleeping bound hand keeps
// its last verified identity; an unbound slot clears it immediately.
inline bool ObserveControllerIdentities(const MetaPairedControllers& observed,
        ControllerIdentityCache& cache) {
    bool changed = false;
    for (size_t hand = 0; hand < cache.hands.size(); ++hand) {
        MetaPairedController live{};
        bool found = false;
        for (size_t index = 0; index < observed.size; ++index) {
            if (PairedControllerHand(observed.controllers[index]) == static_cast<int>(hand)) {
                live = observed.controllers[index];
                found = true;
                break;
            }
        }
        const auto& identity = observed.identities[hand];
        const auto& saved = cache.hands[hand];
        const bool replaced = !found && identity.address &&
            (identity.address != saved.address || identity.serial != saved.serial);
        if (!observed.bound[hand] || observed.rebound[hand] || replaced) {
            if (cache.hands[hand].valid) {
                cache.hands[hand] = {};
                changed = true;
            }
            continue;
        }
        if (!found || !live.address || !live.serial[0] ||
                static_cast<int>(live.battery_percent) < 0 ||
                static_cast<int>(live.battery_percent) > 100 ||
                live.battery_percent != static_cast<float>(
                    static_cast<uint8_t>(live.battery_percent)))
            continue;
        auto& entry = cache.hands[hand];
        const auto battery = static_cast<uint8_t>(live.battery_percent);
        if (entry.valid && entry.address == live.address &&
                entry.serial == live.serial && entry.battery_percent == battery)
            continue;
        entry.valid = true;
        entry.address = live.address;
        entry.serial = live.serial;
        entry.battery_percent = battery;
        changed = true;
    }
    return changed;
}

int ReadMetaPairedControllersWithCache(MetaPairedControllers& output);
int RememberControllerIdentities(const MetaPairedControllers& observed);

}  // namespace vrx
