#include "vrx_controller_nordic_query.h"
#include "vrx_controller_battery_reply.h"

#include <android/hidl/base/1.0/IBase.h>
#include <android/hidl/manager/1.0/IServiceManager.h>
#include <hidl/HidlBinderSupport.h>
#include <hidl/ServiceManagement.h>
#include <hidl/Status.h>
#include <hwbinder/IBinder.h>
#include <hwbinder/Parcel.h>
#include <android/log.h>
#include <sys/mman.h>
#include <sys/stat.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <mutex>
#include <optional>
#include <string_view>

namespace vrx {
namespace {
using android::hardware::IBinder;
using android::hardware::Parcel;
using android::hardware::Status;
using android::hardware::hidl_string;
using android::hidl::base::V1_0::IBase;
using android::sp;

constexpr char kDescriptor[] = "vendor.shadowcreator.hardware.nordic@1.0::INordic";

// Transaction identifiers from the corresponding VRX 1154 BpHwNordic methods.
enum class Query : uint32_t {
    start = 2, memory = 3, bind = 7, unbind = 8, cancel = 9, binding = 10, vibration = 11,
    serial = 17, connection = 18, battery = 19, mac = 25
};

struct NordicDeath final : IBinder::DeathRecipient {
    std::atomic<bool> dead{false};
    void binderDied(const android::wp<IBinder>&) override { dead.store(true); }
};

class Ring final : public NordicSource {
public:
    explicit Ring(sp<IBinder> owner) : owner_(std::move(owner)) {}
    int Attach(int fd) {
        if (owner_->linkToDeath(death_) != android::OK) return -EPIPE;
        base_ = mmap(nullptr, NordicCursor::bytes, PROT_READ, MAP_SHARED, fd, 0);
        return base_ == MAP_FAILED ? -errno : 0;
    }
    ~Ring() override {
        owner_->unlinkToDeath(death_);
        if (base_ != MAP_FAILED) munmap(base_, NordicCursor::bytes);
    }
    void ResetCursor(unsigned hand) override {
        if (hand < cursors_.size()) cursors_[hand] = {};
    }
    int Read(unsigned hand, uint64_t now_ns, NordicImuSample& sample) override {
        if (hand >= cursors_.size()) return -EINVAL;
        if (death_->dead.load()) return -EPIPE;
        return cursors_[hand].Read(base_, NordicCursor::bytes, hand, now_ns, sample);
    }
private:
    sp<IBinder> owner_;
    sp<NordicDeath> death_ = new NordicDeath();
    void* base_ = MAP_FAILED;
    std::array<NordicCursor, 2> cursors_;
};

int GetNordic(sp<IBinder>& binder) {
    const auto manager = android::hardware::defaultServiceManager();
    if (!manager) return -ENODEV;
    auto result = manager->get(kDescriptor, "default");
    if (!result.isOk()) return result.isDeadObject() ? -EPIPE : -EIO;
    const sp<IBase> service = result;
    if (!service) return -ENODEV;
    binder = android::hardware::toBinder(service);
    return binder ? 0 : -ENODEV;
}

int ReadReply(const sp<IBinder>& binder, Query query, std::optional<int32_t> selector,
              Parcel& reply, int32_t& value) {
    Parcel request;
    auto err = request.writeInterfaceToken(kDescriptor);
    if (err == android::OK && selector) err = request.writeInt32(*selector);
    if (err != android::OK) return err;
    err = binder->transact(static_cast<uint32_t>(query), request, &reply, 0);
    if (err != android::OK) return err;
    Status status;
    err = android::hardware::readFromParcel(&status, reply);
    if (err != android::OK) return err;
    if (!status.isOk()) {
        const auto transport = status.transactionError();
        return transport != android::OK ? transport : -EREMOTEIO;
    }
    return reply.readInt32(&value);
}

int Request(const sp<IBinder>& binder, Query query, std::optional<int32_t> selector,
            Parcel& reply, int32_t& value) {
    const int err = ReadReply(binder, query, selector, reply, value);
    if (err) return err;
    return value < 0 ? value : 0;
}

int ReadBinding(const sp<IBinder>& binder, int32_t& binding) {
    // 1154 Nordic_Get_Bind_State +0x38 returns the integer -1 when the HAL
    // helper has not been created. Never treat a Binder permission error as
    // a request to initialize hardware. Do not restart an active helper.
    static std::mutex mutex;
    static std::chrono::steady_clock::time_point retry_after{};
    std::lock_guard lock(mutex);
    Parcel reply;
    const int transport = ReadReply(binder, Query::binding, {}, reply, binding);
    if (transport) return transport;
    if (binding != -1) return binding < 0 ? binding : 0;
    const auto now = std::chrono::steady_clock::now();
    if (now < retry_after) return -EAGAIN;
    retry_after = now + std::chrono::seconds(15);
    // hal_nordic_client_start calls slot 0x70. Original BpHwNordic sends
    // transaction 2 without a selector, then reads Status and an int32.
    // Start may return the stored slot mask, not just zero.
    Parcel start_reply;
    int32_t started = -1;
    const int result = Request(binder, Query::start, {}, start_reply, started);
    if (result) {
        __android_log_print(ANDROID_LOG_WARN, "VrxNordic", "start helper result=%d", result);
        return result;
    }
    Parcel verified;
    const int checked = Request(binder, Query::binding, {}, verified, binding);
    __android_log_print(checked ? ANDROID_LOG_WARN : ANDROID_LOG_INFO, "VrxNordic",
                        "after helper start binding query result=%d", checked);
    return checked;
}

template <typename Consumer>
int StringResult(Query query, int32_t selector, Consumer consume, bool* unavailable = nullptr) {
    sp<IBinder> binder;
    int err = GetNordic(binder);
    if (err != 0) return err;
    Parcel reply;
    int32_t status;
    err = ReadReply(binder, query, selector, reply, status);
    if (err != 0) return err;
    // V251: invalid MAC is a Nordic status in a successful HAL reply.
    // Distinguish it from a Binder permission error (also -1).
    if (query == Query::mac && status == -1) {
        if (unavailable) *unavailable = true;
        return -ENODATA;
    }
    if (status < 0) return status;
    if (status != 0) return -EPROTO;
    size_t handle;
    const void* payload;
    err = reply.readBuffer(sizeof(hidl_string), &handle, &payload);
    if (err != android::OK) return err;
    const auto& text = *static_cast<const hidl_string*>(payload);
    err = android::hardware::readEmbeddedFromParcel(text, reply, handle, 0);
    if (err != android::OK) return err;
    if (!text.size()) return -ENODATA;
    return consume(std::string_view(text.c_str(), text.size()));
}

NordicBindingState SlotNibbles(int32_t value) {
    return {{static_cast<uint8_t>(value & 0xf), static_cast<uint8_t>(value >> 4)}};
}

int HexValue(char digit) {
    if (digit >= '0' && digit <= '9') return digit - '0';
    if (digit >= 'A' && digit <= 'F') return digit - 'A' + 10;
    if (digit >= 'a' && digit <= 'f') return digit - 'a' + 10;
    return -1;
}

bool ValidHand(NordicControllerHand hand) {
    return hand == NordicControllerHand::left || hand == NordicControllerHand::right;
}
}  // namespace

int OpenNordicSource(std::unique_ptr<NordicSource>& source) {
    sp<IBinder> binder;
    int err = GetNordic(binder);
    if (err) return err;
    // VRX 1154 BpHwNordic 0x2cad0, 0x2cd24, 0x2cd50. Map inside
    // the reply lifetime. The Parcel retains ownership of the descriptor.
    Parcel request, reply;
    err = request.writeInterfaceToken(kDescriptor);
    if (err) return err;
    err = binder->transact(static_cast<uint32_t>(Query::memory), request, &reply, 0);
    if (err) return err;
    Status status;
    err = android::hardware::readFromParcel(&status, reply);
    if (err) return err;
    if (!status.isOk()) return -EREMOTEIO;
    const native_handle_t* handle = nullptr;
    err = reply.readNullableNativeHandleNoDup(&handle);
    if (err) return err;
    int32_t bytes = 0;
    err = reply.readInt32(&bytes);
    if (err) return err;
    if (!handle || handle->numFds != 1 || handle->data[0] < 0 ||
            bytes != NordicCursor::bytes) return -EPROTO;
    struct stat st{};
    if (fstat(handle->data[0], &st)) return -errno;
    if (S_ISREG(st.st_mode) && st.st_size < bytes) return -EMSGSIZE;
    auto ring = std::make_unique<Ring>(binder);
    err = ring->Attach(handle->data[0]);
    if (err) return err;
    source = std::move(ring);
    return 0;
}

// S1154 JoystickInterfaceManager uses slot 0/1, unlike the MAC selector 2/4.
// The nonnegative response only acknowledges the request. Poll the slot mask
// to determine whether the pairing actually completed.
static int ChangeBinding(Query op, NordicControllerSlot slot) {
    if (slot != NordicControllerSlot::first && slot != NordicControllerSlot::second)
        return -EINVAL;
    sp<IBinder> binder;
    if (const int error = GetNordic(binder)) return error;
    Parcel reply;
    int32_t status;
    return Request(binder, op, static_cast<int32_t>(slot), reply, status);
}

int RequestNordicPairing(NordicControllerSlot slot) { return ChangeBinding(Query::bind, slot); }
int CancelNordicPairing(NordicControllerSlot slot) { return ChangeBinding(Query::cancel, slot); }
int UnbindNordicController(NordicControllerSlot slot) { return ChangeBinding(Query::unbind, slot); }

int ReadNordicBindingState(NordicBindingState& output) {
    sp<IBinder> binder;
    if (const int error = GetNordic(binder)) return error;
    int32_t binding;
    if (const int error = ReadBinding(binder, binding)) return error;
    if (binding < 0 || binding > 0xff) return -EPROTO;
    output = SlotNibbles(binding);
    return 0;
}

int QueryNordicSlots(NordicBindingState& stored, NordicBindingState& connected) {
    sp<IBinder> binder;
    int err = GetNordic(binder);
    if (err != 0) return err;
    int32_t binding, connection;
    Parcel connection_reply;
    err = ReadBinding(binder, binding);
    if (err != 0) return err;
    err = Request(binder, Query::connection, {}, connection_reply, connection);
    if (err != 0) return err;
    if (binding > 0xff || (connection & ~0x11) != 0) return -EPROTO;
    stored = SlotNibbles(binding);
    connected = SlotNibbles(connection);
    return 0;
}

int QueryNordicAddress(NordicControllerHand hand, NordicControllerAddress& address,
                       bool& unavailable) {
    unavailable = false;
    if (!ValidHand(hand)) return -EINVAL;
    return StringResult(Query::mac, static_cast<int32_t>(hand), [&](std::string_view text) {
        NordicControllerAddress decoded{};
        if (text.size() != decoded.size() * 2) return -EPROTO;
        for (size_t index = 0; index < decoded.size(); ++index) {
            const int high = HexValue(text[2 * index]);
            const int low = HexValue(text[2 * index + 1]);
            if (high < 0 || low < 0) return -EPROTO;
            decoded[index] = static_cast<uint8_t>(high * 16 + low);
        }
        if (std::all_of(decoded.begin(), decoded.end(), [](uint8_t value) { return value == 0; }) ||
                std::all_of(decoded.begin(), decoded.end(), [](uint8_t value) { return value == 0xff; })) {
            return -ENODATA;
        }
        address = decoded;
        return 0;
    }, &unavailable);
}

int QueryNordicSerial(NordicControllerHand hand, NordicControllerSerial& serial) {
    if (!ValidHand(hand)) return -EINVAL;
    const int32_t selector = hand == NordicControllerHand::left ? 0 : 1;
    return StringResult(Query::serial, selector, [&](std::string_view text) {
        if (text.size() != serial.size() - 1 ||
                !std::all_of(text.begin(), text.end(), [](char c) { return c >= '!' && c <= '~'; })) {
            return -EPROTO;
        }
        std::copy(text.begin(), text.end(), serial.begin());
        serial.back() = '\0';
        return 0;
    });
}

int QueryNordicBattery(NordicControllerSlot slot, uint8_t& percent) {
    if (slot != NordicControllerSlot::first && slot != NordicControllerSlot::second) return -EINVAL;
    sp<IBinder> binder;
    int err = GetNordic(binder);
    if (err != 0) return err;
    int32_t level = -1;
    Parcel reply;
    err = ReadReply(binder, Query::battery, static_cast<int32_t>(slot), reply, level);
    return DecodeNordicBatteryReply(err, level, percent);
}
// BpHwNordic::_hidl_Nordic_Set_Vibration (0x2b1a8), int32 -> int32.
int SendNordicPulse(unsigned hand, uint64_t expected, uint32_t word) {
    if (hand > 1 || (word & 1u) != hand || !expected) return -EINVAL;
    NordicControllerAddress mac{};
    bool unavailable = false;
    int rc = QueryNordicAddress(hand ? NordicControllerHand::right : NordicControllerHand::left,
                                mac, unavailable);
    if (rc) return rc;
    uint64_t live = 0;
    for (uint8_t byte : mac) live = (live << 8) | byte;
    if (unavailable || live != expected) return -ENOTCONN;
    sp<IBinder> binder;
    if ((rc = GetNordic(binder))) return rc;
    Parcel reply;
    int32_t result = -1;
    return Request(binder, Query::vibration, static_cast<int32_t>(word), reply, result);
}
}  // namespace vrx
