// Manual, read-only S1154 QVR camera observer. Not installed as a service.
#include "vrx_qvr_camera.h"

#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

namespace {
using namespace vrx::qvr;

constexpr char kTracking[] = "tracking";
constexpr char kCtrlTracking[] = "ctrl-tracking";

uint64_t monotonic_ms() {
    timespec now{};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0;
    return uint64_t(now.tv_sec) * 1000u + uint64_t(now.tv_nsec) / 1000000u;
}

bool shape_ok(const NativeFrame& frame) {
    return frame.width && frame.height &&
           uint64_t(frame.width) * frame.height == frame.byte_count &&
           frame.pixels && frame.byte_count;
}

int64_t signed_delta(uint64_t a, uint64_t b) {
    if (a >= b) {
        const uint64_t value = a - b;
        return value > uint64_t(INT64_MAX) ? INT64_MAX : int64_t(value);
    }
    const uint64_t value = b - a;
    return value > uint64_t(INT64_MAX) ? INT64_MIN : -int64_t(value);
}

void print_frame(const char* stream, const NativeFrame& frame, const Timing& timing,
                 int timing_status, bool geometry_ok) {
    printf("stream=%s frame=%d ts=%llu exposure_ns=%u midpoint_ns=%llu "
           "size=%ux%u bytes=%u shape_ok=%d timing_status=%d\n",
           stream, frame.number, static_cast<unsigned long long>(frame.timestamp),
           timing.duration_ns, static_cast<unsigned long long>(timing.midpoint_ns),
           frame.width, frame.height, frame.byte_count, int(geometry_ok), timing_status);
}

int connect_and_list(Camera& camera, CameraList& list) {
    int status = camera.Connect();
    if (status) {
        fprintf(stderr, "QVR connect failed: %d\n", status);
        return status;
    }
    status = camera.List(list);
    if (status) {
        fprintf(stderr, "QVR enumerate failed: %d\n", status);
        return status;
    }
    printf("QVR cameras: %u\n", list.count);
    for (uint32_t i = 0; i < list.count; ++i) printf("  %s\n", list.names[i]);
    return 0;
}

int single_camera(const char* camera_name, uint32_t wanted_frames, uint32_t timeout_ms) {
    Camera camera;
    CameraList list;
    if (int status = connect_and_list(camera, list)) return status < -ENOENT ? 4 : 3;
    if (!camera_name) return 0;
    int status = camera.Start(camera_name);
    if (status) {
        fprintf(stderr, "QVR start %s failed: %d\n", camera_name, status);
        return 5;
    }
    status = camera.WaitForStart(2000);
    if (status) {
        fprintf(stderr, "QVR wait %s failed: %d\n", camera_name, status);
        camera.Stop();
        return 6;
    }
    char format[64]{};
    char arrangement[64]{};
    status = camera.Layout(format, arrangement);
    printf("camera=%s layout_format=%s arrangement=%s layout_status=%d\n",
           camera_name, status ? "unknown" : format, status ? "unknown" : arrangement, status);

    uint32_t acquired = 0;
    uint32_t valid = 0;
    uint32_t malformed = 0;
    uint64_t first_number = 0;
    uint64_t last_number = 0;
    uint64_t min_duration = UINT64_MAX;
    uint64_t max_duration = 0;
    const uint64_t deadline = monotonic_ms() + timeout_ms;
    while (acquired < wanted_frames && monotonic_ms() < deadline) {
        NativeFrame frame{};
        int32_t number = -1;
        status = camera.Acquire(frame, number);
        if (status == -EAGAIN) {
            usleep(1000);
            continue;
        }
        if (status) {
            fprintf(stderr, "QVR acquire failed: %d\n", status);
            camera.Stop();
            return 7;
        }
        ++acquired;
        Timing timing{};
        const int timing_status = decode_timing(frame.timestamp, frame.exposure_metadata, &timing);
        const bool geometry_ok = shape_ok(frame);
        if (!timing_status && geometry_ok) {
            ++valid;
            if (!first_number) first_number = uint64_t(number);
            last_number = uint64_t(number);
            if (timing.duration_ns < min_duration) min_duration = timing.duration_ns;
            if (timing.duration_ns > max_duration) max_duration = timing.duration_ns;
        } else {
            ++malformed;
        }
        if (acquired <= 8 || timing_status || !geometry_ok)
            print_frame(camera_name, frame, timing, timing_status, geometry_ok);
        const int released = camera.Release(number);
        if (released) {
            fprintf(stderr, "QVR release frame %d failed: %d\n", number, released);
            camera.Stop();
            return 8;
        }
    }
    const int stopped = camera.Stop();
    printf("summary camera=%s acquired=%u valid=%u malformed=%u "
           "first=%llu last=%llu exposure_min_ns=%llu exposure_max_ns=%llu stop=%d\n",
           camera_name, acquired, valid, malformed,
           static_cast<unsigned long long>(first_number),
           static_cast<unsigned long long>(last_number),
           valid ? static_cast<unsigned long long>(min_duration) : 0ull,
           valid ? static_cast<unsigned long long>(max_duration) : 0ull,
           stopped);
    if (!valid) return 9;
    return stopped ? 10 : 0;
}

struct HeldFrame {
    NativeFrame frame{};
    int32_t number = -1;
    bool held = false;

    int acquire(Camera& camera) {
        const int status = camera.Acquire(frame, number);
        if (!status) held = true;
        return status;
    }

    int release(Camera& camera) {
        if (!held) return 0;
        const int status = camera.Release(number);
        if (!status) held = false;
        return status;
    }
};

int dual_stream(uint32_t wanted_pairs, uint32_t timeout_ms) {
    Camera tracking;
    Camera control;
    CameraList list;
    if (int status = connect_and_list(tracking, list)) return status < -ENOENT ? 4 : 3;
    int status = control.Connect();
    if (status) {
        fprintf(stderr, "QVR second client connect failed: %d\n", status);
        return 3;
    }
    status = tracking.Start(kTracking);
    if (status) {
        fprintf(stderr, "QVR start %s failed: %d\n", kTracking, status);
        return 5;
    }
    status = control.Start(kCtrlTracking);
    if (status) {
        fprintf(stderr, "QVR start %s failed: %d\n", kCtrlTracking, status);
        tracking.Stop();
        return 5;
    }
    status = tracking.WaitForStart(2000);
    if (status) {
        fprintf(stderr, "QVR wait %s failed: %d\n", kTracking, status);
        control.Stop();
        tracking.Stop();
        return 6;
    }
    status = control.WaitForStart(2000);
    if (status) {
        fprintf(stderr, "QVR wait %s failed: %d\n", kCtrlTracking, status);
        control.Stop();
        tracking.Stop();
        return 6;
    }
    char tf[64]{}, ta[64]{}, cf[64]{}, ca[64]{};
    const int tl = tracking.Layout(tf, ta);
    const int cl = control.Layout(cf, ca);
    printf("layout tracking=%s/%s status=%d control=%s/%s status=%d\n",
           tl ? "unknown" : tf, tl ? "unknown" : ta, tl,
           cl ? "unknown" : cf, cl ? "unknown" : ca, cl);

    uint32_t pairs = 0;
    uint32_t valid = 0;
    uint32_t malformed = 0;
    int64_t min_delta = INT64_MAX;
    int64_t max_delta = INT64_MIN;
    uint64_t max_abs_delta = 0;
    uint64_t tracking_duration_min = UINT64_MAX, tracking_duration_max = 0;
    uint64_t control_duration_min = UINT64_MAX, control_duration_max = 0;
    const uint64_t deadline = monotonic_ms() + timeout_ms;
    HeldFrame a, b;
    while (pairs < wanted_pairs && monotonic_ms() < deadline) {
        const int sa = a.held ? 0 : a.acquire(tracking);
        const int sb = b.held ? 0 : b.acquire(control);
        if ((sa && sa != -EAGAIN) || (sb && sb != -EAGAIN)) {
            fprintf(stderr, "QVR dual acquire failed: tracking=%d control=%d\n", sa, sb);
            a.release(tracking);
            b.release(control);
            control.Stop();
            tracking.Stop();
            return 7;
        }
        if (!a.held || !b.held) {
            usleep(1000);
            continue;
        }
        ++pairs;
        Timing at{}, bt{};
        const int ats = decode_timing(a.frame.timestamp, a.frame.exposure_metadata, &at);
        const int bts = decode_timing(b.frame.timestamp, b.frame.exposure_metadata, &bt);
        const bool ok = !ats && !bts && shape_ok(a.frame) && shape_ok(b.frame);
        if (ok) {
            ++valid;
            const int64_t delta = signed_delta(b.frame.timestamp, a.frame.timestamp);
            if (delta < min_delta) min_delta = delta;
            if (delta > max_delta) max_delta = delta;
            const uint64_t magnitude = delta < 0 ? uint64_t(-(delta + 1)) + 1 : uint64_t(delta);
            if (magnitude > max_abs_delta) max_abs_delta = magnitude;
            if (at.duration_ns < tracking_duration_min) tracking_duration_min = at.duration_ns;
            if (at.duration_ns > tracking_duration_max) tracking_duration_max = at.duration_ns;
            if (bt.duration_ns < control_duration_min) control_duration_min = bt.duration_ns;
            if (bt.duration_ns > control_duration_max) control_duration_max = bt.duration_ns;
        } else {
            ++malformed;
        }
        if (pairs <= 8 || !ok) {
            print_frame(kTracking, a.frame, at, ats, shape_ok(a.frame));
            print_frame(kCtrlTracking, b.frame, bt, bts, shape_ok(b.frame));
            printf("pair=%u ctrl_minus_tracking_ns=%lld\n", pairs,
                   static_cast<long long>(signed_delta(b.frame.timestamp, a.frame.timestamp)));
        }
        const int ar = a.release(tracking);
        const int br = b.release(control);
        if (ar || br) {
            fprintf(stderr, "QVR dual release failed: tracking=%d control=%d\n", ar, br);
            a.release(tracking);
            b.release(control);
            control.Stop();
            tracking.Stop();
            return 8;
        }
        a = {};
        b = {};
    }
    if (a.held) a.release(tracking);
    if (b.held) b.release(control);
    const int cs = control.Stop();
    const int ts = tracking.Stop();
    printf("dual summary pairs=%u valid=%u malformed=%u "
           "ctrl_minus_tracking_min_ns=%lld max_ns=%lld max_abs_ns=%llu "
           "tracking_exposure_ns=%llu..%llu control_exposure_ns=%llu..%llu "
           "tracking_stop=%d control_stop=%d\n",
           pairs, valid, malformed,
           valid ? static_cast<long long>(min_delta) : 0ll,
           valid ? static_cast<long long>(max_delta) : 0ll,
           static_cast<unsigned long long>(max_abs_delta),
           valid ? static_cast<unsigned long long>(tracking_duration_min) : 0ull,
           valid ? static_cast<unsigned long long>(tracking_duration_max) : 0ull,
           valid ? static_cast<unsigned long long>(control_duration_min) : 0ull,
           valid ? static_cast<unsigned long long>(control_duration_max) : 0ull,
           ts, cs);
    if (!valid) return 9;
    return ts || cs ? 10 : 0;
}

void usage(const char* program) {
    fprintf(stderr,
            "usage: %s [--list] [--camera NAME] [--frames N] [--timeout-ms N]\n"
            "       %s --dual [--frames N] [--timeout-ms N]\n"
            "\n"
            "The observer only acquires and releases frames; it does not write\n"
            "exposure, create FMQ transport, or register ICameraProvider.\n",
            program, program);
}
}  // namespace

int main(int argc, char** argv) {
    const char* camera_name = nullptr;
    uint32_t wanted_frames = 20;
    uint32_t timeout_ms = 3000;
    bool list_only = false;
    bool dual = false;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--help") == 0) {
            usage(argv[0]);
            return 0;
        }
        if (strcmp(argv[i], "--list") == 0) {
            list_only = true;
            continue;
        }
        if (strcmp(argv[i], "--dual") == 0) {
            dual = true;
            continue;
        }
        if (strcmp(argv[i], "--camera") == 0 && i + 1 < argc) {
            camera_name = argv[++i];
            continue;
        }
        if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) {
            const unsigned long value = strtoul(argv[++i], nullptr, 10);
            if (!value || value > 10000) {
                usage(argv[0]);
                return 2;
            }
            wanted_frames = static_cast<uint32_t>(value);
            continue;
        }
        if (strcmp(argv[i], "--timeout-ms") == 0 && i + 1 < argc) {
            const unsigned long value = strtoul(argv[++i], nullptr, 10);
            if (!value || value > 60000) {
                usage(argv[0]);
                return 2;
            }
            timeout_ms = static_cast<uint32_t>(value);
            continue;
        }
        usage(argv[0]);
        return 2;
    }
    if (dual && (list_only || camera_name)) {
        usage(argv[0]);
        return 2;
    }
    return dual ? dual_stream(wanted_frames, timeout_ms)
                : single_camera(camera_name, wanted_frames, timeout_ms);
}
