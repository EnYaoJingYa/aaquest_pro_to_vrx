#pragma once

#include <array>
#include <cerrno>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace vrx::qvr {

inline constexpr uint32_t kRequestMagic = 0x56525148u;   // "HQRV"
inline constexpr uint32_t kResponseMagic = 0x56525248u;  // "HRRV"
inline constexpr uint16_t kVersion = 2;
inline constexpr uint16_t kKindSample = 1;
inline constexpr size_t kRequestBytes = 48;
inline constexpr size_t kResponseBytes = 96;
// The SCTRL optical observation and prediction target are distinct.
inline constexpr uint64_t kMaxObservationAgeNs = 80'000'000ULL;
inline constexpr uint64_t kMaxPredictionNs = 100'000'000ULL;
inline constexpr uint64_t kCurrentToleranceNs = 5'000'000ULL;
inline constexpr char kInterfaceDescriptor[] =
    "vendor.vrx.controller@1.0::IHeadProvider";
inline constexpr uint32_t kSampleTransaction = 1;

struct SampleRequest {
    uint32_t sequence = 0;
    int64_t target_ns = 0;
    int64_t measurement_ns = 0;  // Zero only for a head-only readiness probe.
};

struct SampleResponse {
    uint32_t sequence = 0;
    int32_t status = 0;
    int64_t target_ns = 0;
    int64_t captured_ns = 0;
    std::array<float, 4> rotation{0, 0, 0, 1};
    std::array<float, 3> position{};
    float quality = 0;
    uint32_t tracking_state = 0;
    std::array<float, 3> publish_delta{};
    int64_t measurement_ns = 0;
};

inline void Put16(uint8_t* output, size_t offset, uint16_t value) {
    output[offset] = static_cast<uint8_t>(value);
    output[offset + 1] = static_cast<uint8_t>(value >> 8);
}

inline void Put32(uint8_t* output, size_t offset, uint32_t value) {
    for (size_t i = 0; i < 4; ++i)
        output[offset + i] = static_cast<uint8_t>(value >> (i * 8));
}

inline void Put64(uint8_t* output, size_t offset, uint64_t value) {
    for (size_t i = 0; i < 8; ++i)
        output[offset + i] = static_cast<uint8_t>(value >> (i * 8));
}

inline void PutFloat(uint8_t* output, size_t offset, float value) {
    uint32_t bits = 0;
    std::memcpy(&bits, &value, sizeof(bits));
    Put32(output, offset, bits);
}

inline uint16_t Get16(const uint8_t* input, size_t offset) {
    return static_cast<uint16_t>(input[offset]) |
        static_cast<uint16_t>(input[offset + 1]) << 8;
}

inline uint32_t Get32(const uint8_t* input, size_t offset) {
    uint32_t value = 0;
    for (size_t i = 0; i < 4; ++i)
        value |= static_cast<uint32_t>(input[offset + i]) << (i * 8);
    return value;
}

inline uint64_t Get64(const uint8_t* input, size_t offset) {
    uint64_t value = 0;
    for (size_t i = 0; i < 8; ++i)
        value |= static_cast<uint64_t>(input[offset + i]) << (i * 8);
    return value;
}

inline float GetFloat(const uint8_t* input, size_t offset) {
    const uint32_t bits = Get32(input, offset);
    float value = 0;
    std::memcpy(&value, &bits, sizeof(value));
    return value;
}

inline bool Zero(const uint8_t* input, size_t begin, size_t end) {
    for (size_t i = begin; i < end; ++i)
        if (input[i] != 0) return false;
    return true;
}

inline std::array<uint8_t, kRequestBytes> Encode(const SampleRequest& request) {
    std::array<uint8_t, kRequestBytes> output{};
    Put32(output.data(), 0, kRequestMagic);
    Put16(output.data(), 4, kVersion);
    Put16(output.data(), 6, kKindSample);
    Put32(output.data(), 8, request.sequence);
    Put64(output.data(), 16, static_cast<uint64_t>(request.target_ns));
    Put64(output.data(), 24, static_cast<uint64_t>(request.measurement_ns));
    return output;
}

inline int Parse(const std::array<uint8_t, kRequestBytes>& input,
                 SampleRequest& request) {
    request = {};
    if (Get32(input.data(), 0) != kRequestMagic ||
            Get16(input.data(), 4) != kVersion ||
            Get16(input.data(), 6) != kKindSample ||
            !Zero(input.data(), 12, 16) ||
            !Zero(input.data(), 32, kRequestBytes))
        return -EPROTO;
    const int64_t target = static_cast<int64_t>(Get64(input.data(), 16));
    const int64_t measurement = static_cast<int64_t>(Get64(input.data(), 24));
    if (target <= 0 || measurement < 0 || measurement > target ||
            (measurement && uint64_t(target - measurement) > kMaxObservationAgeNs))
        return -EPROTO;
    request.measurement_ns = measurement;
    request.sequence = Get32(input.data(), 8);
    request.target_ns = target;
    return 0;
}

inline std::array<uint8_t, kResponseBytes> Encode(const SampleResponse& response) {
    std::array<uint8_t, kResponseBytes> output{};
    Put32(output.data(), 0, kResponseMagic);
    Put16(output.data(), 4, kVersion);
    Put16(output.data(), 6, kKindSample);
    Put32(output.data(), 8, response.sequence);
    Put32(output.data(), 12, static_cast<uint32_t>(response.status));
    Put64(output.data(), 16, static_cast<uint64_t>(response.target_ns));
    Put64(output.data(), 24, static_cast<uint64_t>(response.captured_ns));
    for (size_t i = 0; i < 4; ++i)
        PutFloat(output.data(), 32 + i * 4, response.rotation[i]);
    for (size_t i = 0; i < 3; ++i)
        PutFloat(output.data(), 48 + i * 4, response.position[i]);
    PutFloat(output.data(), 60, response.quality);
    Put32(output.data(), 64, response.tracking_state);
    for (size_t i = 0; i < 3; ++i)
        PutFloat(output.data(), 68 + i * 4, response.publish_delta[i]);
    Put64(output.data(), 80, static_cast<uint64_t>(response.measurement_ns));
    return output;
}

inline int Parse(const std::array<uint8_t, kResponseBytes>& input,
                 SampleResponse& response) {
    response = {};
    if (Get32(input.data(), 0) != kResponseMagic ||
            Get16(input.data(), 4) != kVersion ||
            Get16(input.data(), 6) != kKindSample ||
            !Zero(input.data(), 88, kResponseBytes))
        return -EPROTO;
    response.sequence = Get32(input.data(), 8);
    response.status = static_cast<int32_t>(Get32(input.data(), 12));
    response.target_ns = static_cast<int64_t>(Get64(input.data(), 16));
    response.captured_ns = static_cast<int64_t>(Get64(input.data(), 24));
    for (size_t i = 0; i < 4; ++i)
        response.rotation[i] = GetFloat(input.data(), 32 + i * 4);
    for (size_t i = 0; i < 3; ++i)
        response.position[i] = GetFloat(input.data(), 48 + i * 4);
    response.quality = GetFloat(input.data(), 60);
    response.tracking_state = Get32(input.data(), 64);
    for (size_t i = 0; i < 3; ++i)
        response.publish_delta[i] = GetFloat(input.data(), 68 + i * 4);
    response.measurement_ns = static_cast<int64_t>(Get64(input.data(), 80));
    return 0;
}

inline bool Finite3(const std::array<float, 3>& value) {
    return std::isfinite(value[0]) && std::isfinite(value[1]) && std::isfinite(value[2]);
}

inline bool ValidSample(const SampleResponse& response, uint32_t sequence,
                        uint64_t target_ns, uint64_t measurement_ns = 0) {
    if (response.status != 0 || response.sequence != sequence ||
            measurement_ns > target_ns ||
            (measurement_ns && target_ns - measurement_ns > kMaxObservationAgeNs) ||
            response.measurement_ns != static_cast<int64_t>(measurement_ns) ||
            !Finite3(response.publish_delta) ||
            !(response.tracking_state & (1u << 2)) ||
            response.target_ns != static_cast<int64_t>(target_ns) ||
            response.captured_ns <= 0 ||
            static_cast<uint64_t>(response.captured_ns) > target_ns ||
            target_ns - static_cast<uint64_t>(response.captured_ns) > kMaxPredictionNs ||
            !std::isfinite(response.quality) || response.quality <= 0 ||
            response.quality > 1 || !Finite3(response.position))
        return false;
    double displacement = 0;
    for (float v : response.publish_delta) displacement += double(v) * v;
    if (measurement_ns ? !(displacement > 0 && displacement < 0.01) : displacement != 0)
        return false;
    double squared_norm = 0;
    for (float component : response.rotation) {
        if (!std::isfinite(component)) return false;
        squared_norm += static_cast<double>(component) * component;
    }
    return squared_norm >= 0.98 && squared_norm <= 1.02;
}

static_assert(kRequestBytes == 48);
static_assert(kResponseBytes == 96);
static_assert(offsetof(SampleRequest, target_ns) == 8);
static_assert(offsetof(SampleResponse, captured_ns) == 16);

}  // namespace vrx::qvr
