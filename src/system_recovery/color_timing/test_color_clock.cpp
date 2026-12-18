#include "color_clock_exact.h"
#include <cstdio>
using namespace vrx;

static QvrColorPair input() {
    QvrColorPair pair{};
    pair.timestamps = {1'000'000'000, 1'000'010'000};
    pair.exposures = {{{1'000'000, 100},{1'000'000, 120}}};
    pair.readouts = {{{400'000,600'000},{400'000,0}}};
    pair.clocks = {920'000'000,920'000'100,1'020'000'100,0,920'000'100};
    return pair;
}

int main() {
    constexpr std::array<int64_t,2> offsets{1000,-2000};
    constexpr std::array<uint64_t,2> defaults{600'000,800'000};
    std::array<VrxColorTiming,2> v{};
    QvrColorPair p=input();
    VrxColorClock production_clock;
    if (production_clock.Convert(p,offsets,defaults,120000,v)) return 1;
    if (v[0].first_row_start_ns != 900001000 ||
        v[0].center_exposure_ns != 900801000 ||
        v[1].first_row_start_ns != 900008000 ||
        v[1].center_exposure_ns != 900908000 ||
        !v[0].measured_readout || v[1].measured_readout) return 2;
    if (production_clock.Convert(p,offsets,defaults,120000,v)!=-ESTALE) return 3;
    if (v[0].first_row_start_ns != 900001000 || v[1].center_exposure_ns != 900908000) return 4;
    VrxColorClock invalid_clock;
    p.readouts[1].output_skew_ns=-1;
    if (invalid_clock.Convert(p,offsets,defaults,120000,v)!=-ERANGE) return 5;
    p = input();
    p.exposures[1].duration_ns=0;
    if (invalid_clock.Convert(p,offsets,defaults,120000,v)!=-ENODATA) return 6;
    p=input();
    if (invalid_clock.Convert(p,offsets,defaults,100000,v)!=-ESTALE) return 7;
    if (invalid_clock.Convert(p,offsets,defaults,0,v)!=-EINVAL) return 8;
    p.clocks.read_after_boottime_monotonic_ns += 60000;
    if (invalid_clock.Convert(p,offsets,defaults,120000,v)!=-EAGAIN) return 9;
    p=input();
    p.timestamps={1'021'000'000,1'021'000'000};
    if (invalid_clock.Convert(p,offsets,defaults,120000,v)!=-ESTALE) return 10;
    if (v[0].first_row_start_ns != 900001000 || v[1].center_exposure_ns != 900908000) return 11;
    std::puts("PASS stereo first row/center, real-vs-default readout, replay, reversed skew, missing exposure, inter-eye mismatch, tolerance, wide bracket, future, no partial output");
    return 0;
}