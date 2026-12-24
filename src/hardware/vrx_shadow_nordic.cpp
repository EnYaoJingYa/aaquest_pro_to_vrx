#include "vrx_shadow_nordic.h"
#include <android/log.h>
#include <errno.h>

namespace vrx {
namespace {
using ::android::hardware::hidl_string;
using ::android::sp;
using ::vendor::shadowcreator::hardware::nordic::V1_0::INordic;

int hex(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

int parse_serial(const hidl_string& raw, unsigned side, ShadowInventory* output) {
    const std::string value = raw.c_str();
    __android_log_print(ANDROID_LOG_INFO, "VrxController", "INordic serial side=%u value=%s",
                        side, value.c_str());
    std::string text = value;
    if (text.size() == 17 && text[1] == 'S' && text[2] == 'N' && text[3] == ':') {
        const char expected = side ? 'R' : 'L';
        if (text[0] != expected) return -EPROTO;
        text.erase(0, 4);
    }
    if (text.size() != 13) return -EPROTO;
    bool nonzero = false;
    for (size_t i = 0; i < text.size(); ++i) {
        const unsigned char c = text[i];
        if (c < 0x21 || c > 0x7e || c == ':') return -EPROTO;
        nonzero |= c != '0';
        output->serial[side][i] = char(c);
    }
    output->serial[side][13] = 0;
    return nonzero ? 0 : -EPROTO;
}

int parse_mac(const hidl_string& raw, unsigned side, ShadowInventory* output) {
    const std::string value = raw.c_str();
    __android_log_print(ANDROID_LOG_INFO, "VrxController", "INordic MAC side=%u value=%s",
                        side, value.c_str());
    std::string text = value;
    if (text.size() == 17 && text[1] == 'M' && text[2] == 'A' && text[3] == 'C' &&
        text[4] == ':') {
        const char expected = side ? 'R' : 'L';
        if (text[0] != expected) return -EPROTO;
        text.erase(0, 5);
    }
    uint8_t address[6]{};
    size_t used = 0;
    for (size_t i = 0; i < text.size();) {
        if (text[i] == ':' || text[i] == '-') {
            ++i;
            continue;
        }
        if (i + 1 >= text.size() || used == 6) return -EPROTO;
        const int hi = hex(text[i]), lo = hex(text[i + 1]);
        if (hi < 0 || lo < 0) return -EPROTO;
        address[used++] = uint8_t((hi << 4) | lo);
        i += 2;
    }
    if (used != 6 || (!address[0] && !address[1] && !address[2] && !address[3] &&
                      !address[4] && !address[5])) return -EPROTO;
    if (side && !__builtin_memcmp(address, output->address[0], 6)) return -EPROTO;
    for (size_t i = 0; i < 6; ++i) output->address[side][i] = address[i];
    return 0;
}

int get_string(const sp<INordic>& service, bool serial, unsigned side, hidl_string* text) {
    int32_t status = -1;
    bool called = false;
    const auto callback = [&](int32_t result, const hidl_string& value) {
        status = result;
        *text = value;
        called = true;
    };
    // SN uses 0=left, 1=right. Controller MAC uses the receiver command
    // selector: 2 returns LMAC and 4 returns RMAC. Selector 1 returns the
    // host HMAC and is not a controller identity; selector 0 has no parser.
    const int32_t selector = serial ? static_cast<int32_t>(side) : (side ? 4 : 2);
    const auto result = serial ? service->Nordic_Get_SN(selector, callback)
                               : service->Nordic_Get_MAC(selector, callback);
    __android_log_print(ANDROID_LOG_INFO, "VrxController",
                        "INordic %s side=%u selector=%d transport=%d called=%d status=%d value=%s",
                        serial ? "SN" : "MAC", side, selector, result.isOk(), called, status,
                        called ? text->c_str() : "");
    if (!result.isOk() || !called) return -EIO;
    return status == 0 ? 0 : status < 0 ? status : -EPROTO;
}
}  // namespace

int shadowInventory(ShadowInventory* output) {
    if (!output) return -EINVAL;
    *output = {};
    const auto service = INordic::getService("default", false);
    if (!service) return -ENODEV;
    const auto state = service->Nordic_Get_Bind_State();
    if (!state.isOk()) return -EIO;
    const int32_t mask = state;
    __android_log_print(ANDROID_LOG_INFO, "VrxController", "INordic bind state=%d", mask);
    if (mask < 0 || (mask & ~0x11)) return -EPROTO;
    output->mask = uint32_t(mask);
    const auto connected = service->Nordic_Get_Connect_State();
    __android_log_print(ANDROID_LOG_INFO, "VrxController",
                        "INordic connect state transport=%d value=%d",
                        connected.isOk(), connected.isOk() ? int32_t(connected) : -1);
    int first_error = 0;
    for (unsigned side = 0; side < 2; ++side) {
        if (!(mask & (side ? 16 : 1))) continue;
        hidl_string serial, mac;
        int serial_status = get_string(service, true, side, &serial);
        if (!serial_status) serial_status = parse_serial(serial, side, output);
        int mac_status = get_string(service, false, side, &mac);
        if (!mac_status) mac_status = parse_mac(mac, side, output);
        __android_log_print(ANDROID_LOG_INFO, "VrxController",
                            "INordic side=%u SN=%d MAC=%d", side, serial_status, mac_status);
        if (!first_error) first_error = serial_status ? serial_status : mac_status;
    }
    return first_error;
}
}  // namespace vrx
