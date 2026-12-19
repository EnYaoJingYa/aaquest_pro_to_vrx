#include "vrx_ssc_temperature_sample.h"

#include <aidl/vrx/hardware/imutemperature/BnImuTemperature.h>
#include <android/binder_manager.h>
#include <android/binder_process.h>
#include <android/log.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

// Lenovo 1154 libssc owns a single ssc_qmi_connection pointer here. Link
// against that library with its native libc++ ABI in the ODM executable.
class ssc_connection {
public:
    explicit ssc_connection(std::function<void(const unsigned char*, size_t)>);
    ~ssc_connection();
    void send_request(const std::string&, bool);
private:
    void* connection_;
};

extern "C" int android_get_control_socket(const char*);

namespace {
constexpr char tag[] = "VrxSscImuTemperature";
constexpr std::string_view sensor_type = "sensor_temperature";
using Uid = std::array<uint64_t, 2>;
constexpr Uid lookup_uid{0xabababababababab, 0xabababababababab};
constexpr uint32_t request_suid = 512;
constexpr uint32_t event_suid = 768;
constexpr uint32_t request_attributes = 1;
constexpr uint32_t event_attributes = 128;
constexpr uint32_t request_sensor_config = 513;
constexpr uint32_t event_sensor_sample = 1025;
constexpr uint32_t event_sensor_error = 130;

// Sensor client messages are the stock SNS protobufs. Only their bounded
// scalar and length-delimited fields are needed by this reporting service.
struct Field {
    uint32_t number;
    uint32_t wire;
    uint64_t value = 0;
    std::string_view bytes;
};

class Proto {
public:
    explicit Proto(std::string_view bytes) : bytes_(bytes) {}
    bool Next(Field& field) {
        if (bytes_.empty() || !valid_) return false;
        uint64_t key;
        if (!Varint(key) || key < 8 || key >> 3 >= (1u << 29)) return Fail();
        field = {static_cast<uint32_t>(key >> 3), static_cast<uint32_t>(key & 7), 0, {}};
        switch (field.wire) {
        case 0: return Varint(field.value);
        case 1: return Fixed(8, field.value);
        case 2: {
            uint64_t length;
            if (!Varint(length) || length > bytes_.size()) return Fail();
            field.bytes = bytes_.substr(0, static_cast<size_t>(length));
            bytes_.remove_prefix(static_cast<size_t>(length));
            return true;
        }
        case 5: return Fixed(4, field.value);
        default: return Fail();
        }
    }
    bool Valid() const { return valid_; }

private:
    bool Fail() { valid_ = false; return false; }
    bool Varint(uint64_t& value) {
        value = 0;
        for (unsigned shift = 0; shift < 64 && !bytes_.empty(); shift += 7) {
            const auto byte = static_cast<uint8_t>(bytes_.front());
            bytes_.remove_prefix(1);
            if (shift == 63 && byte > 1) return Fail();
            value |= static_cast<uint64_t>(byte & 127) << shift;
            if (!(byte & 128)) return true;
        }
        return Fail();
    }
    bool Fixed(size_t length, uint64_t& value) {
        if (bytes_.size() < length) return Fail();
        value = 0;
        std::memcpy(&value, bytes_.data(), length);
        bytes_.remove_prefix(length);
        return true;
    }
    std::string_view bytes_;
    bool valid_ = true;
};

void Varint(std::string& output, uint64_t value) {
    while (value >= 128) {
        output.push_back(static_cast<char>((value & 127) | 128));
        value >>= 7;
    }
    output.push_back(static_cast<char>(value));
}

void Fixed32(std::string& output, uint8_t field, uint32_t value) {
    output.push_back(static_cast<char>((field << 3) | 5));
    output.append(reinterpret_cast<const char*>(&value), sizeof(value));
}

void Bytes(std::string& output, uint8_t field, std::string_view bytes) {
    output.push_back(static_cast<char>((field << 3) | 2));
    Varint(output, bytes.size());
    output.append(bytes);
}

std::optional<Uid> ParseUid(std::string_view bytes) {
    Uid uid{};
    unsigned present = 0;
    Proto message(bytes);
    Field field;
    while (message.Next(field)) {
        if ((field.number == 1 || field.number == 2) && field.wire == 1) {
            uid[field.number - 1] = field.value;
            present |= 1u << (field.number - 1);
        }
    }
    if (!message.Valid() || present != 3 || uid == Uid{}) return std::nullopt;
    return uid;
}

std::string Request(Uid uid, uint32_t id, std::string_view payload) {
    std::string sensor;
    sensor.push_back(0x09);
    sensor.append(reinterpret_cast<const char*>(&uid[0]), sizeof(uid[0]));
    sensor.push_back(0x11);
    sensor.append(reinterpret_cast<const char*>(&uid[1]), sizeof(uid[1]));
    std::string request;
    if (!payload.empty()) Bytes(request, 2, payload);
    std::string message;
    Bytes(message, 1, sensor);
    Fixed32(message, 2, id);
    // Select APSS and non-wakeup delivery. The temperature feed should not
    // wake the headset while suspended.
    Bytes(message, 3, std::string_view("\x08\x01\x10\x01", 4));
    Bytes(message, 4, request);
    return message;
}

struct Candidate {
    Uid uid;
    std::string name;
    std::string vendor;
    std::string type;
    float min_rate = 0;
    float max_rate = 0;
    bool replied = false;

    bool IsHeadsetImu() const {
        std::string model = name;
        std::transform(model.begin(), model.end(), model.begin(),
                       [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
        return model.compare(0, 8, "icm4x6xx") == 0 && vendor == "TDK-Invensense" &&
            type == sensor_type && min_rate > 0;
    }
};

bool ParseAttributes(std::string_view bytes, Candidate& candidate) {
    Proto attributes(bytes);
    Field entry;
    while (attributes.Next(entry)) {
        if (entry.number != 1 || entry.wire != 2) continue;
        Proto attribute(entry.bytes);
        Field field;
        uint32_t id = UINT32_MAX;
        std::string_view value;
        while (attribute.Next(field)) {
            if (field.number == 1 && field.wire == 0) id = static_cast<uint32_t>(field.value);
            if (field.number == 2 && field.wire == 2) value = field.bytes;
        }
        if (!attribute.Valid()) return false;
        Proto values(value);
        while (values.Next(field)) {
            if (field.number != 1 || field.wire != 2) continue;
            Proto data(field.bytes);
            Field item;
            while (data.Next(item)) {
                if (item.number == 2 && item.wire == 2 && item.bytes.size() <= 96) {
                    // SSC attributes are also produced from C buffers that
                    // include their final terminator in the protobuf length.
                    auto value = item.bytes;
                    if (!value.empty() && value.back() == '\0') value.remove_suffix(1);
                    if (value.find('\0') != std::string_view::npos) return false;
                    if (id == 0) candidate.name = value;
                    if (id == 1) candidate.vendor = value;
                    if (id == 2) candidate.type = value;
                }
                if (id == 6 && item.number == 3 && item.wire == 5) {
                    const auto hz = __builtin_bit_cast(float, static_cast<uint32_t>(item.value));
                    if (!std::isfinite(hz) || hz <= 0) continue;
                    if (!candidate.min_rate || hz < candidate.min_rate) candidate.min_rate = hz;
                    candidate.max_rate = std::max(candidate.max_rate, hz);
                }
            }
            if (!data.Valid()) return false;
        }
        if (!values.Valid()) return false;
    }
    return attributes.Valid();
}

std::optional<float> ParseTemperature(std::string_view bytes) {
    Proto sample(bytes);
    uint64_t status = 0;
    std::optional<float> temperature;
    Field field;
    while (sample.Next(field)) {
        if (field.number == 1 && (field.wire == 5 || (field.wire == 2 && field.bytes.size() == 4))) {
            if (temperature) return std::nullopt;
            auto raw = static_cast<uint32_t>(field.value);
            if (field.wire == 2) std::memcpy(&raw, field.bytes.data(), 4);
            temperature = __builtin_bit_cast(float, raw);
        }
        if (field.number == 2 && field.wire == 0) status = field.value;
    }
    if (!sample.Valid() || status != 3 || !temperature || !std::isfinite(*temperature))
        return std::nullopt;
    return temperature;
}

uint64_t MonotonicNs() {
    timespec now{};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0;
    return static_cast<uint64_t>(now.tv_sec) * 1'000'000'000 + now.tv_nsec;
}

class Source {
public:
    bool Open() {
        connection_ = std::make_unique<ssc_connection>([this](const unsigned char* bytes, size_t count) {
            Event({reinterpret_cast<const char*>(bytes), count});
        });
        std::string lookup;
        Bytes(lookup, 1, sensor_type);
        // The two boolean fields request one snapshot containing all sensors.
        lookup.append("\x10\x00\x18\x00", 4);
        connection_->send_request(Request(lookup_uid, request_suid, lookup), false);
        std::unique_lock lock(mutex_);
        if (!changed_.wait_for(lock, std::chrono::seconds(6), [this] { return lookup_received_; }))
            return Error("SUID discovery timed out");
        if (candidates_.empty()) return Error("no sensor_temperature SUIDs");
        std::vector<Uid> ids;
        for (const auto& candidate : candidates_) ids.push_back(candidate.uid);
        lock.unlock();
        for (const auto& id : ids)
            connection_->send_request(Request(id, request_attributes, {}), false);
        lock.lock();
        if (!changed_.wait_for(lock, std::chrono::seconds(6), [this] {
                return std::all_of(candidates_.begin(), candidates_.end(),
                                   [](const Candidate& item) { return item.replied; });
            })) return Error("attribute discovery timed out");
        float rate = 0;
        for (const auto& candidate : candidates_) {
            __android_log_print(ANDROID_LOG_INFO, tag,
                "SSC temperature name=%s vendor=%s type=%s rate=%.3f..%.3f",
                candidate.name.c_str(), candidate.vendor.c_str(), candidate.type.c_str(),
                candidate.min_rate, candidate.max_rate);
            if (!candidate.IsHeadsetImu()) continue;
            if (selected_) return Error("multiple ICM4x6xx temperature SUIDs");
            selected_ = candidate.uid;
            rate = candidate.min_rate;
        }
        if (!selected_) return Error("no bound ICM4x6xx temperature SUID");
        const auto id = *selected_;
        lock.unlock();
        std::string config;
        Fixed32(config, 1, __builtin_bit_cast(uint32_t, rate));
        connection_->send_request(Request(id, request_sensor_config, config), false);
        lock.lock();
        if (!changed_.wait_for(lock, std::chrono::seconds(12), [this] {
                return sample_.has_value() || service_error_;
            })) return Error("no reliable ICM4x6xx sample");
        return sample_.has_value();
    }

    int Latest(vrx::SscTemperatureSample& output) {
        const std::lock_guard lock(mutex_);
        if (service_error_) return -EIO;
        if (!sample_) return -ENODATA;
        output = *sample_;
        return 0;
    }

private:
    static bool Error(const char* message) {
        __android_log_write(ANDROID_LOG_ERROR, tag, message);
        return false;
    }

    void Discover(std::string_view payload) {
        Proto message(payload);
        Field field;
        std::vector<Candidate> found;
        std::string_view type;
        while (message.Next(field)) {
            if (field.number == 1 && field.wire == 2) type = field.bytes;
            if (field.number != 2 || field.wire != 2) continue;
            const auto uid = ParseUid(field.bytes);
            if (!uid || found.size() == 16) return;
            if (std::none_of(found.begin(), found.end(), [&](const Candidate& item) { return item.uid == *uid; }))
                found.push_back(Candidate{.uid = *uid, .name = {}, .vendor = {}, .type = {}});
        }
        if (!message.Valid() || type != sensor_type) return;
        candidates_ = std::move(found);
        lookup_received_ = true;
        changed_.notify_one();
    }

    void Event(std::string_view bytes) {
        const auto received = MonotonicNs();
        Proto message(bytes);
        Field field;
        std::optional<Uid> sender;
        while (message.Next(field)) {
            if (field.number == 1 && field.wire == 2) sender = ParseUid(field.bytes);
        }
        if (!message.Valid() || !sender) return;
        message = Proto(bytes);
        const std::lock_guard lock(mutex_);
        while (message.Next(field)) {
            if (field.number != 2 || field.wire != 2) continue;
            Proto entry(field.bytes);
            Field item;
            uint32_t id = 0;
            uint64_t ticks = 0;
            std::string_view payload;
            while (entry.Next(item)) {
                if (item.number == 1 && item.wire == 5) id = static_cast<uint32_t>(item.value);
                if (item.number == 2 && item.wire == 1) ticks = item.value;
                if (item.number == 3 && item.wire == 2) payload = item.bytes;
            }
            if (!entry.Valid()) continue;
            if (id == event_suid && *sender == lookup_uid && !lookup_received_) Discover(payload);
            if (id == event_attributes) {
                auto candidate = std::find_if(candidates_.begin(), candidates_.end(),
                                              [&](const Candidate& item) { return item.uid == *sender; });
                if (candidate != candidates_.end() && !candidate->replied &&
                        ParseAttributes(payload, *candidate)) {
                    candidate->replied = true;
                    changed_.notify_one();
                }
            }
            if (!selected_ || *sender != *selected_) continue;
            if (id == event_sensor_error) {
                Error("selected temperature sensor returned SSC sensor error");
                sample_.reset();
                service_error_ = true;
                changed_.notify_one();
            }
            if (id != event_sensor_sample || !ticks || !received) continue;
            const auto temperature = ParseTemperature(payload);
            if (temperature && (!sample_ || ticks > sample_->ssc_ticks)) {
                if (count_ == 0 || count_ == 4) __android_log_print(ANDROID_LOG_INFO, tag,
                    "ICM4x6xx temperature sample=%u ssc_ticks=%llu host_received_ns=%llu celsius=%.3f",
                    count_ + 1, static_cast<unsigned long long>(ticks),
                    static_cast<unsigned long long>(received), *temperature);
                ++count_;
                sample_ = vrx::SscTemperatureSample{ticks, received, *temperature};
                service_error_ = false;
                changed_.notify_one();
            }
        }
    }

    std::mutex mutex_;
    std::condition_variable changed_;
    std::vector<Candidate> candidates_;
    std::optional<Uid> selected_;
    std::optional<vrx::SscTemperatureSample> sample_;
    bool lookup_received_ = false;
    bool service_error_ = false;
    unsigned count_ = 0;
    // Destroy the stock connection and its callback thread before any state.
    std::unique_ptr<ssc_connection> connection_;
};
using aidl::vrx::hardware::imutemperature::BnImuTemperature;
using aidl::vrx::hardware::imutemperature::TemperatureSample;

class TemperatureService final : public BnImuTemperature {
public:
    explicit TemperatureService(Source& source) : source_(source) {}

    ndk::ScopedAStatus getLatest(TemperatureSample* result) override {
        if (AIBinder_getCallingUid() != 1000)
            return ndk::ScopedAStatus::fromExceptionCode(EX_SECURITY);
        vrx::SscTemperatureSample sample{};
        const int status = source_.Latest(sample);
        if (status) return ndk::ScopedAStatus::fromServiceSpecificError(status);
        result->sscTicks = static_cast<int64_t>(sample.ssc_ticks);
        result->receivedMonotonicNs = static_cast<int64_t>(sample.received_monotonic_ns);
        result->celsius = sample.celsius;
        return ndk::ScopedAStatus::ok();
    }

private:
    Source& source_;
};
} // namespace

int main() {
    const int socket = android_get_control_socket(vrx::ssc_temperature_socket_name);
    if (socket < 0 || listen(socket, 4) != 0) {
        __android_log_write(ANDROID_LOG_ERROR, tag, "init temperature socket unavailable");
        return 1;
    }
    try {
        Source source;
        if (!source.Open()) return 2;
        auto service = ndk::SharedRefBase::make<TemperatureService>(source);
        const std::string instance = std::string(TemperatureService::descriptor) + "/default";
        const auto registered = AServiceManager_addService(service->asBinder().get(), instance.c_str());
        if (registered != STATUS_OK) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "IMU temperature Binder registration=%d", registered);
            return 5;
        }
        ABinderProcess_startThreadPool();
        __android_log_print(ANDROID_LOG_INFO, tag, "registered %s", instance.c_str());
        for (;;) {
            const int client = accept4(socket, nullptr, nullptr, SOCK_CLOEXEC);
            if (client == -1) {
                if (errno == EINTR) continue;
                return 3;
            }
            vrx::SscTemperatureSample sample{};
            const int status = source.Latest(sample);
            if (!status) send(client, &sample, sizeof(sample), MSG_NOSIGNAL | MSG_DONTWAIT);
            else if (status != -ENODATA)
                __android_log_print(ANDROID_LOG_ERROR, tag, "temperature socket source error=%d", status);
            close(client);
        }
    } catch (const std::exception& error) {
        __android_log_print(ANDROID_LOG_ERROR, tag, "SSC connection failed: %s", error.what());
        return 4;
    }
}

