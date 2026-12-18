#include "composed_exposure.h"
#include <cstdio>
using namespace vrx;
using Wire = meta::ExposureGainSettings;

static Wire wire(std::array<MetaExposureGainPair,4> values, uint32_t n=4) {
    Wire result{};
    std::memcpy(result.bytes.data(), &n, sizeof(n));
    for (size_t i=0;i<values.size();++i)
        std::memcpy(result.bytes.data()+8+16*i, &values[i], sizeof(values[i]));
    return result;
}
static auto bounds() {
    std::array<NativeCameraLimits,2> limits{};
    for (auto& lane:limits) {
        lane.min_exposure_ns=500000; lane.max_exposure_ns=3000000;
        lane.min_iso=100; lane.max_iso=200;
    }
    return limits;
}
static bool sentinel(std::array<QvrNativeExposureGain,2> a) {
    return a[0].exposure==77 && a[0].gain==11 && a[1].exposure==88 && a[1].gain==12;
}
int main() {
    const std::array<MetaExposureGainPair,4> good{{{0.002,1.25},{0.002,1.25},{0.001,1.55},{0.001,1.55}}};
    auto limits=bounds();
    std::array<QvrNativeExposureGain,2> out{};
    if (ComposeExposure(wire(good),limits,out)) return 1;
    if (out[0].exposure!=2000000 || out[0].gain!=125 ||
        out[1].exposure!=1000000 || out[1].gain!=155) return 2;
    constexpr std::array<QvrNativeExposureGain,2> keep{{{77,11},{88,12}}};
    out=keep;
    if (ComposeExposure(wire(good,5),limits,out)!=-EINVAL || !sentinel(out)) return 3;
    auto fail=good; fail[3].gain=std::numeric_limits<double>::quiet_NaN();
    if (ComposeExposure(wire(fail),limits,out)!=-ERANGE || !sentinel(out)) return 4;
    fail=good; fail[3].gain=1.56;
    if (ComposeExposure(wire(fail),limits,out)!=-ENOTSUP || !sentinel(out)) return 5;
    limits[1].max_iso=140;
    if (ComposeExposure(wire(good),limits,out)!=-ERANGE || !sentinel(out)) return 6;
    limits=bounds(); limits[1].min_exposure_ns=1500000;
    if (ComposeExposure(wire(good),limits,out)!=-ERANGE || !sentinel(out)) return 7;
    limits=bounds();
    if (ComposeExposure(wire(good),limits,std::span(out).first(1))!=-EINVAL || !sentinel(out)) return 8;
    std::puts("PASS wire decode, paired numeric conversion, lane bounds, malformed count, nonfinite, asymmetric pair, short output, atomic rejection");
    return 0;
}