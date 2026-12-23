// S1154 SSC protocol. Only requests sensor IDs, attributes and physical data.
#include "vrx_ssc.h"

#include <android/log.h>
#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstring>
#include <ctime>
#include <deque>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

class ssc_connection {
public:
    explicit ssc_connection(std::function<void(const unsigned char*, size_t)>);
    ~ssc_connection();
    void send_request(const std::string&, bool);
private:
    void* connection_;
};

namespace vrx::sns {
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
    // Deliver to APSS without waking the board from suspend.
    Bytes(message, 3, std::string_view("\x08\x01\x10\x01", 4));
    Bytes(message, 4, request);
    return message;
}

struct Candidate {
    Uid uid;
    std::string name;
    std::string vendor;
    std::string type;
    std::vector<float> rates;
    bool replied = false;

    bool matches(std::string_view kind) const {
        std::string model = name;
        std::transform(model.begin(), model.end(), model.begin(),
                       [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        return model.compare(0, 8, "icm4x6xx") == 0 && vendor == "TDK-Invensense" &&
               type == kind && !rates.empty();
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
                    if (candidate.rates.size() >= 128) return false;
                    candidate.rates.push_back(hz);
                }
            }
            if (!data.Valid()) return false;
        }
        if (!values.Valid()) return false;
    }
    return attributes.Valid();
}


constexpr char tag[] = "VrxImu";
constexpr std::string_view kinds[] = {"accel", "gyro", "sensor_temperature"};
constexpr uint64_t ticks_hz = 19200000;

uint64_t now() {
    timespec ts{};
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) return 0;
    return static_cast<uint64_t>(ts.tv_sec) * 1000000000 + ts.tv_nsec;
}

VrxImuAnchor anchor() {
    VrxImuAnchor result{};
    result.before_ns = now();
    asm volatile("isb; mrs %0,cntvct_el0; mrs %1,cntfrq_el0"
                 : "=r"(result.ticks), "=r"(result.frequency) :: "memory");
    result.after_ns = now();
    return result;
}

template<class Consumer>
void events(std::string_view bytes, Consumer consume) {
    if (bytes.empty() || bytes.size() > 1024*1024) return;
    Proto outer(bytes);
    Field f;
    std::optional<Uid> uid;
    while (outer.Next(f)) {
        if (f.number == 1 && f.wire == 2) {
            if (uid) return;
            uid = ParseUid(f.bytes);
            if (!uid) return;
        }
    }
    if (!outer.Valid() || !uid) return;
    Proto message(bytes);
    while (message.Next(f)) {
        if (f.number != 2 || f.wire != 2) continue;
        Proto event(f.bytes);
        Field item;
        uint64_t ticks = 0;
        uint32_t id = 0;
        std::string_view payload;
        while (event.Next(item)) {
            if (item.number == 1 && item.wire == 5) id = item.value;
            if (item.number == 2 && item.wire == 1) ticks = item.value;
            if (item.number == 3 && item.wire == 2) payload = item.bytes;
        }
        if (event.Valid() && id) consume(*uid, id, ticks, payload);
    }
}

class Discovery {
    std::mutex mutex;
    std::condition_variable ready;
    std::vector<Candidate> choices;
    std::string_view kind;
    bool found = false;

    void lookup(std::string_view payload) {
        Proto message(payload);
        Field f;
        std::vector<Candidate> list;
        std::string_view name;
        while (message.Next(f)) {
            if (f.number == 1 && f.wire == 2) name = f.bytes;
            if (f.number != 2 || f.wire != 2) continue;
            auto uid = ParseUid(f.bytes);
            if (!uid || list.size() >= 16) return;
            Candidate sensor{};
            sensor.uid = *uid;
            list.push_back(sensor);
        }
        if (!message.Valid() || name != kind) return;
        choices = std::move(list);
        found = true;
    }

public:
    bool find(std::string_view name, Candidate& selected) {
        kind = name;
        ssc_connection connection([this](const unsigned char* data, size_t length) {
            std::lock_guard lock(mutex);
            events({reinterpret_cast<const char*>(data), length},
                   [&](Uid uid, uint32_t id, uint64_t, std::string_view payload) {
                if (id == event_suid && uid == lookup_uid && !found) lookup(payload);
                if (id == event_attributes) {
                    for (auto& c : choices) {
                        if (c.uid != uid || c.replied) continue;
                        Candidate parsed{};
                        parsed.uid = uid;
                        if (!ParseAttributes(payload, parsed)) return;
                        parsed.replied = true;
                        c = std::move(parsed);
                    }
                }
                ready.notify_all();
            });
        });
        std::string request;
        Bytes(request, 1, name);
        request.append("\x10\x00\x18\x00", 4);
        connection.send_request(Request(lookup_uid, request_suid, request), false);
        std::unique_lock lock(mutex);
        if (!ready.wait_for(lock, std::chrono::seconds(6), [&] { return found; })) return false;
        for (const auto& c : choices) {
            auto uid = c.uid;
            lock.unlock();
            connection.send_request(Request(uid, request_attributes, {}), false);
            lock.lock();
        }
        if (!ready.wait_for(lock, std::chrono::seconds(6), [&] {
                return std::all_of(choices.begin(), choices.end(), [](auto& c) { return c.replied; });
            })) return false;
        unsigned matches = 0;
        for (const auto& c : choices) {
            const bool candidate = c.matches(kind);
            __android_log_print(ANDROID_LOG_INFO, tag,
                                "SSC candidate kind=%.*s name=%s vendor=%s type=%s "
                                "rates=%zu match=%d",
                                static_cast<int>(kind.size()), kind.data(),
                                c.name.c_str(), c.vendor.c_str(), c.type.c_str(),
                                c.rates.size(), int(candidate));
            for (const float rate : c.rates) {
                __android_log_print(ANDROID_LOG_INFO, tag,
                                    "SSC candidate rate kind=%.*s value=%.9g",
                                    static_cast<int>(kind.size()), kind.data(), rate);
            }
            if (!candidate) continue;
            selected = c;
            ++matches;
        }
        if (matches != 1) {
            __android_log_print(ANDROID_LOG_ERROR, tag,
                                "SSC discovery kind=%.*s choices=%zu matches=%u",
                                static_cast<int>(kind.size()), kind.data(),
                                choices.size(), matches);
        }
        return matches == 1;
    }
};

bool sample(std::string_view payload, unsigned width, VrxMotion& result) {
    Proto sensor(payload);
    Field f;
    unsigned count = 0;
    uint64_t status = 0;
    while (sensor.Next(f)) {
        if (f.number == 2 && f.wire == 0) status = f.value;
        if (f.number != 1) continue;
        if (f.wire == 5 && count < width) {
            result.axis[count++] = __builtin_bit_cast(float, static_cast<uint32_t>(f.value));
        } else if (f.wire == 2 && f.bytes.size() % 4 == 0 && f.bytes.size()/4 <= width-count) {
            std::memcpy(result.axis + count, f.bytes.data(), f.bytes.size());
            count += f.bytes.size()/4;
        } else return false;
    }
    return sensor.Valid() && count == width && status == 3 &&
           std::all_of(result.axis, result.axis + width, [](float x) { return std::isfinite(x); });
}

class Capture final : public Session {
    const ImuDevice device;
    const Publish publish;
    std::mutex mutex;
    std::condition_variable ready;
    std::deque<VrxMotion> samples[3];
    uint64_t last[3]{};
    uint64_t begin_tick = 0;
    uint64_t previous_capture = 0;
    VrxImuAnchor reference{};
    uint64_t delivered = 0, dropped = 0;
    bool failed = false;
    std::unique_ptr<ssc_connection> channels[3];

    void drop(const char* reason) {
        ++dropped;
        if ((dropped & (dropped-1)) == 0)
            __android_log_print(ANDROID_LOG_WARN, tag, "discarded=%llu reason=%s",
                                static_cast<unsigned long long>(dropped), reason);
    }

    void drain(const VrxImuAnchor& clock) {
        auto& accel = samples[0];
        auto& gyro = samples[1];
        auto& temp = samples[2];
        while (!gyro.empty() && !accel.empty() && !temp.empty()) {
            const auto g = gyro.front();
            if (accel.back().ticks < g.ticks) break;
            gyro.pop_front();
            while (accel.size() > 1 && accel[1].ticks <= g.ticks) accel.pop_front();
            while (temp.size() > 1 && temp[1].ticks <= g.ticks) temp.pop_front();
            if (accel.front().ticks > g.ticks || temp.front().ticks > g.ticks) {
                drop("no prior observation");
                continue;
            }
            const auto& next = accel.front().ticks == g.ticks ? accel.front() : accel[1];
            VrxImuPair pair{clock, accel.front(), next, g, temp.front(),
                            static_cast<uint64_t>(1.5 * ticks_hz / device.motion_hz),
                            static_cast<uint64_t>(3.0 * ticks_hz / device.temperature_hz)};
            VrxImuPacket packet{};
            if (vrx_pair_imu(&pair, &packet) || packet.tracking_ns <= previous_capture) {
                drop("timing");
                continue;
            }
            previous_capture = packet.tracking_ns;
            publish(packet);
            if (++delivered == 1) ready.notify_all();
        }
    }

    void receive(unsigned index, const unsigned char* data, size_t size) {
        const auto received = now();
        std::lock_guard lock(mutex);
        if (failed) return;
        const auto clock = anchor();
        if (!received || clock.frequency != ticks_hz || clock.after_ns < clock.before_ns ||
            clock.after_ns-clock.before_ns > 50000 || clock.ticks < reference.ticks) {
            drop("counter");
            return;
        }
        const auto elapsed = clock.after_ns - reference.after_ns;
        const auto delta = clock.ticks - reference.ticks;
        const auto expected = (delta / 12)*625 + (delta % 12)*625/12;
        if (elapsed + 1000000 < expected || expected + 1000000 < elapsed) {
            // Suspend or a changed counter epoch invalidates every pending pair.
            for (auto& queue : samples) queue.clear();
            begin_tick = clock.ticks;
            drop("clock discontinuity");
        }
        reference = clock;
        events({reinterpret_cast<const char*>(data), size},
               [&](Uid uid, uint32_t id, uint64_t tick, std::string_view bytes) {
            if (uid != device.ids[index] || failed) return;
            if (id == event_sensor_error) {
                failed = true;
                ready.notify_all();
                __android_log_print(ANDROID_LOG_ERROR, tag, "SSC error channel=%u", index);
                return;
            }
            if (id != event_sensor_sample) return;
            VrxMotion m{tick, received, {}};
            if (tick < begin_tick || tick <= last[index] || tick > clock.ticks ||
                !sample(bytes, index == 2 ? 1 : 3, m)) {
                drop("SSC sample");
                return;
            }
            last[index] = tick;
            auto& queue = samples[index];
            if (queue.size() == 128) {
                queue.pop_front();
                drop("queue limit");
            }
            queue.push_back(m);
        });
        if (!failed) drain(clock);
    }

public:
    Capture(const ImuDevice& input, Publish output) : device(input), publish(std::move(output)) {}
    bool live() override {
        std::lock_guard lock(mutex);
        return vrx_imu_live(now(), previous_capture, failed);
    }
    bool open() {
        reference = anchor();
        begin_tick = reference.ticks;
        if (!begin_tick || !reference.after_ns || reference.frequency != ticks_hz) return false;
        for (unsigned i : {2u, 0u, 1u}) {
            channels[i] = std::make_unique<ssc_connection>([this, i](const unsigned char* p, size_t n) {
                receive(i, p, n);
            });
            std::string config;
            const float rate = i == 2 ? device.temperature_hz : device.motion_hz;
            Fixed32(config, 1, __builtin_bit_cast(uint32_t, rate));
            channels[i]->send_request(Request(device.ids[i], request_sensor_config, config), false);
        }
        std::unique_lock lock(mutex);
        return ready.wait_for(lock, std::chrono::seconds(4), [&] { return delivered || failed; }) &&
               vrx_imu_live(now(), previous_capture, failed);
    }
    ~Capture() override {
        {
            std::lock_guard lock(mutex);
            failed = true;
        }
        for (auto& channel : channels) channel.reset();
        __android_log_print(ANDROID_LOG_INFO, tag, "closed produced=%llu discarded=%llu",
                            static_cast<unsigned long long>(delivered), static_cast<unsigned long long>(dropped));
    }
};
}  // namespace vrx::sns

namespace vrx {
bool discover_imu(ImuDevice& device) {
    sns::Candidate channels[3];
    for (unsigned i = 0; i < 3; ++i) {
        if (!sns::Discovery().find(sns::kinds[i], channels[i])) {
            __android_log_print(ANDROID_LOG_ERROR, sns::tag, "missing or ambiguous SSC channel %u", i);
            return false;
        }
        device.ids[i] = channels[i].uid;
    }
    if (device.ids[0] == device.ids[1] || device.ids[1] == device.ids[2] ||
        device.ids[0] == device.ids[2]) {
        __android_log_print(ANDROID_LOG_ERROR, sns::tag, "SSC IMU ids are not distinct");
        return false;
    }
    device.motion_hz = 0;
    auto& gyro = channels[1].rates;
    for (const float rate : channels[0].rates) {
        if (rate < 20 || rate > 2000 || std::find(gyro.begin(), gyro.end(), rate) == gyro.end()) continue;
        if (!device.motion_hz || rate > device.motion_hz) device.motion_hz = rate;
    }
    device.temperature_hz = 0;
    for (const float rate : channels[2].rates) {
        if (rate > 0 && (!device.temperature_hz || rate < device.temperature_hz)) device.temperature_hz = rate;
    }
    if (device.motion_hz <= 0 || device.temperature_hz < 0.25f) {
        __android_log_print(ANDROID_LOG_ERROR, sns::tag,
                            "SSC IMU has no usable rate motion_hz=%g temperature_hz=%g",
                            device.motion_hz, device.temperature_hz);
        return false;
    }
    __android_log_print(ANDROID_LOG_INFO, sns::tag,
                        "SSC IMU selected motion_hz=%g temperature_hz=%g",
                        device.motion_hz, device.temperature_hz);
    return true;
}

std::unique_ptr<Session> start_imu(const ImuDevice& device, Publish publish) {
    auto capture = std::make_unique<sns::Capture>(device, std::move(publish));
    if (!capture->open()) return {};
    return capture;
}
}  // namespace vrx
