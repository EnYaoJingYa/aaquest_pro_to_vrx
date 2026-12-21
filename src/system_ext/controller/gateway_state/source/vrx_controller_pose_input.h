#pragma once

#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstring>

namespace vrx {

struct ControllerPose {
    std::array<float, 4> orientation;
    std::array<float, 3> position;
};

struct ControllerGatewayPose {
    unsigned hand = 0;
    uint32_t sequence = 0;
    int64_t target_ns = 0;
    int64_t measurement_ns = 0;
    float quality = 0;
    uint64_t epoch = 0;
    ControllerPose grip{};
    ControllerPose aim{};
    ControllerPose body{};
    std::array<float, 3> linear_velocity{};
    std::array<float, 3> angular_velocity{};
    std::array<float, 3> linear_acceleration{};
    std::array<float, 3> angular_acceleration{};
};

// Undo only the position added by SolverThread::publish. The hand IMU,
// velocities and orientation have no such translation. Operate on the
// consumed packet copy so each observation is corrected exactly once.
inline void RemoveSctrlPublication(ControllerGatewayPose& sample,
                                   const std::array<float, 3>& delta) {
    for (size_t i = 0; i < delta.size(); ++i) {
        sample.body.position[i] -= delta[i];
        sample.grip.position[i] -= delta[i];
        sample.aim.position[i] -= delta[i];
    }
}

inline bool Finite(const ControllerPose& pose) {
    double norm = 0;
    for (float value : pose.orientation) {
        if (!std::isfinite(value)) return false;
        norm += double(value) * value;
    }
    for (float value : pose.position) if (!std::isfinite(value)) return false;
    return std::abs(norm - 1.0) < 0.02;
}

inline bool Finite(const std::array<float, 3>& value) {
    return std::isfinite(value[0]) && std::isfinite(value[1]) && std::isfinite(value[2]);
}

template<class T>
T ReadLittle(const uint8_t* source, size_t offset) {
    T value{};
    std::memcpy(&value, source + offset, sizeof(value));
    return value;
}

template<class T>
void WriteLittle(uint8_t* destination, size_t offset, T value) {
    std::memcpy(destination + offset, &value, sizeof(value));
}

inline void ReadPose(const uint8_t* source, size_t offset, ControllerPose& pose) {
    for (size_t i = 0; i < 4; ++i)
        pose.orientation[i] = ReadLittle<float>(source, offset + i * sizeof(float));
    for (size_t i = 0; i < 3; ++i)
        pose.position[i] = ReadLittle<float>(source, offset + (4 + i) * sizeof(float));
}

inline void ReadVector(const uint8_t* source, size_t offset, std::array<float, 3>& value) {
    for (size_t i = 0; i < 3; ++i)
        value[i] = ReadLittle<float>(source, offset + i * sizeof(float));
}

// Java gateway protocol v2. This is private to the adapter and is not a HIDL ABI.
inline int DecodeControllerGatewayPose(const std::array<uint8_t, 184>& bytes,
                                       ControllerGatewayPose& output) {
    output = {};
    if (ReadLittle<uint32_t>(bytes.data(), 0) != 0x5658504fu
            || ReadLittle<uint16_t>(bytes.data(), 4) != 5
            || ReadLittle<uint16_t>(bytes.data(), 10) != 0
            || ReadLittle<uint32_t>(bytes.data(), 156) != 0) return -EPROTO;
    const uint16_t kind = ReadLittle<uint16_t>(bytes.data(), 6);
    const uint8_t hand = bytes[8], valid = bytes[9];
    if (kind != 1 || valid != 1 || hand > 1) return (kind == 2 && valid == 0) ? -ECANCELED : -EINVAL;
    output.hand = hand;
    output.sequence = ReadLittle<uint32_t>(bytes.data(), 12);
    output.target_ns = ReadLittle<int64_t>(bytes.data(), 16);
    output.measurement_ns = ReadLittle<int64_t>(bytes.data(), 24);
    output.quality = ReadLittle<float>(bytes.data(), 32);
    const uint32_t connected = ReadLittle<uint32_t>(bytes.data(), 36);
    output.epoch = ReadLittle<uint64_t>(bytes.data(), 40);
    ReadPose(bytes.data(), 48, output.grip);
    ReadPose(bytes.data(), 76, output.aim);
    ReadVector(bytes.data(), 104, output.linear_velocity);
    ReadVector(bytes.data(), 116, output.angular_velocity);
    ReadPose(bytes.data(), 128, output.body);
    ReadVector(bytes.data(), 160, output.linear_acceleration);
    ReadVector(bytes.data(), 172, output.angular_acceleration);
    if (connected != 1 || output.epoch == 0 || output.target_ns <= 0
            || output.measurement_ns <= 0 || output.measurement_ns > output.target_ns
            // Java's LocalProbe accepts the measured ~54.7 ms QVR capture
            // latency inside a bounded 80 ms window. Applying an older
            // 50 ms gate here silently dropped those otherwise valid frames.
            || output.target_ns - output.measurement_ns > 80'000'000
            || !(output.quality > 0 && output.quality <= 1)
            || !Finite(output.grip) || !Finite(output.aim) || !Finite(output.body)
            || !Finite(output.linear_velocity) || !Finite(output.angular_velocity)
            || !Finite(output.linear_acceleration) || !Finite(output.angular_acceleration)) {
        output = {};
        return -ENODATA;
    }
    return 0;
}

struct ControllerHapticCommand {
    unsigned hand = 0;
    uint32_t request = 0;
    int64_t duration_ns = 0;
    float frequency_hz = 0;
    float amplitude = 0;
};

inline int EncodeControllerHapticCommand(
        const ControllerHapticCommand& command,
        std::array<uint8_t, 32>& output) {
    output = {};
    if (command.hand > 1 || !command.request || command.duration_ns <= 0
            || !std::isfinite(command.frequency_hz) || command.frequency_hz < 0
            || !std::isfinite(command.amplitude) || command.amplitude < 0
            || command.amplitude > 1) return -EINVAL;
    uint8_t* p = output.data();
    WriteLittle<uint32_t>(p, 0, 0x5658434fu);
    WriteLittle<uint16_t>(p, 4, 1);
    WriteLittle<uint16_t>(p, 6, 1);
    p[8] = static_cast<uint8_t>(command.hand);
    WriteLittle<uint32_t>(p, 12, command.request);
    WriteLittle<int64_t>(p, 16, command.duration_ns);
    WriteLittle<float>(p, 24, command.frequency_hz);
    WriteLittle<float>(p, 28, command.amplitude);
    return 0;
}

struct ControllerHapticResult {
    unsigned hand = 0;
    uint32_t request = 0;
    bool success = false;
};

inline int DecodeControllerHapticResult(
        const std::array<uint8_t, 184>& bytes,
        ControllerHapticResult& output) {
    output = {};
    if (ReadLittle<uint32_t>(bytes.data(), 0) != 0x5658504fu
            || ReadLittle<uint16_t>(bytes.data(), 4) != 5
            || ReadLittle<uint16_t>(bytes.data(), 6) != 3
            || bytes[8] > 1 || bytes[9] > 1
            || ReadLittle<uint16_t>(bytes.data(), 10) != 0
            || ReadLittle<uint32_t>(bytes.data(), 156) != 0) return -EPROTO;
    output.hand = bytes[8];
    output.request = ReadLittle<uint32_t>(bytes.data(), 12);
    output.success = bytes[9] == 1;
    if (!output.request
            || ReadLittle<uint32_t>(bytes.data(), 16) != (output.success ? 1u : 0u))
        return -EPROTO;
    return 0;
}

struct ControllerGatewayEvent {
    unsigned hand = 0;
    uint32_t sequence = 0;
    int64_t factory_timestamp = 0;
    int32_t identifier = 0;
    int32_t component = 0;
    float value = 0;
    float y = 0;
};

inline bool KnownVrxControl(int32_t identifier, int32_t component) {
    switch (identifier) {
    case 2: return component == 1 || component == 2 || component == 5; // thumbstick
    case 4: return component == 2 || component == 4;                   // trigger
    case 8: return component == 1;                                    // system
    case 17:
    case 18:
    case 19:
    case 20: return component == 1 || component == 2;                 // face buttons/touch
    case 29: return component == 1;                                   // menu
    case 33: return component == 4;                                   // squeeze
    default: return false;
    }
}

inline int DecodeControllerGatewayEvent(
        const std::array<uint8_t, 184>& bytes,
        ControllerGatewayEvent& output) {
    output = {};
    if (ReadLittle<uint32_t>(bytes.data(), 0) != 0x5658504fu
            || ReadLittle<uint16_t>(bytes.data(), 4) != 5
            || ReadLittle<uint16_t>(bytes.data(), 6) != 4
            || bytes[8] > 1 || bytes[9] != 1
            || ReadLittle<uint16_t>(bytes.data(), 10) != 0
            || ReadLittle<uint32_t>(bytes.data(), 156) != 0) return -EPROTO;
    output.hand = bytes[8];
    output.sequence = ReadLittle<uint32_t>(bytes.data(), 12);
    output.factory_timestamp = ReadLittle<int64_t>(bytes.data(), 16);
    output.identifier = ReadLittle<int32_t>(bytes.data(), 24);
    output.component = ReadLittle<int32_t>(bytes.data(), 28);
    output.value = ReadLittle<float>(bytes.data(), 32);
    output.y = ReadLittle<float>(bytes.data(), 36);
    if (!output.sequence || output.factory_timestamp <= 0
            || !KnownVrxControl(output.identifier, output.component)
            || !std::isfinite(output.value) || !std::isfinite(output.y)) {
        output = {};
        return -ENODATA;
    }
    if ((output.component == 1 || output.component == 2)
            && output.value != 0 && output.value != 1) {
        output = {};
        return -EPROTO;
    }
    return 0;
}

struct ControllerPoseInput {
    std::array<uint8_t, 152> bytes{};
    explicit operator bool() const { return status()[0] == 2; }
    std::array<int32_t, 2> status() const {
        return {ReadLittle<int32_t>(bytes.data(), 0x10),
                ReadLittle<int32_t>(bytes.data(), 0x14)};
    }
};

// Encode the raw 152-byte vendor PoseInput consumed by Quest v74's
// RemoteSelftrackedDevice. The first eight bytes are the controller address;
// 0x08 is the capture timestamp, 0x10/0x14 are the two 6DoF status words,
// 0x18..0x33 is body pose, 0x34..0x63 are four dynamics vectors, 0x64 is
// the processing flag, and 0x80 is prediction quality.
inline int EncodeControllerBodyPose(
        uint64_t address, int64_t timestamp_ns, const ControllerPose& body,
        const std::array<float, 3>& linear_velocity,
        const std::array<float, 3>& angular_velocity,
        const std::array<float, 3>& linear_acceleration,
        const std::array<float, 3>& angular_acceleration,
        float quality, ControllerPoseInput& output) {
    output = {};
    if (!address || timestamp_ns <= 0 || !Finite(body)
            || !Finite(linear_velocity) || !Finite(angular_velocity)
            || !Finite(linear_acceleration) || !Finite(angular_acceleration)
            || !(quality > 0 && quality <= 1)) return -EINVAL;
    uint8_t* p = output.bytes.data();
    WriteLittle<uint64_t>(p, 0x00, address);
    WriteLittle<int64_t>(p, 0x08, timestamp_ns);
    WriteLittle<int32_t>(p, 0x10, 2);
    WriteLittle<int32_t>(p, 0x14, 2);
    size_t cursor = 0x18;
    for (float value : body.orientation) {
        WriteLittle<float>(p, cursor, value);
        cursor += sizeof(float);
    }
    for (float value : body.position) {
        WriteLittle<float>(p, cursor, value);
        cursor += sizeof(float);
    }
    if (cursor != 0x34) return -EPROTO;
    for (const auto* vector : {&angular_velocity, &linear_velocity,
                               &angular_acceleration, &linear_acceleration}) {
        for (float value : *vector) {
            WriteLittle<float>(p, cursor, value);
            cursor += sizeof(float);
        }
    }
    if (cursor != 0x64) return -EPROTO;
    p[0x64] = 1;
    WriteLittle<float>(p, 0x80, quality);
    return 0;
}

} // namespace vrx
