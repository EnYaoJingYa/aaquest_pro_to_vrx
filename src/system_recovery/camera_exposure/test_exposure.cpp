#include "exposure_exact.h"
#include <cstdio>
using namespace vrx;

static MetaExposureGainRequest input() {
    MetaExposureGainRequest r{};
    r.count=4;
    r.cameras[0]=r.cameras[1]={0.002,1.25};
    r.cameras[2]=r.cameras[3]={0.001,1.55};
    return r;
}
static bool sentinel(std::array<QvrNativeExposureGain,2> a) {
    return a[0].exposure==77 && a[0].gain==11 && a[1].exposure==88 && a[1].gain==12;
}
int main() {
    auto r=input();
    std::array<QvrNativeExposureGain,2> out{};
    if (EncodeVrx1154IotExposure(r,out)) return 1;
    if (out[0].exposure!=2000000 || out[0].gain!=125 ||
        out[1].exposure!=1000000 || out[1].gain!=155) return 2;
    constexpr std::array<QvrNativeExposureGain,2> reset{{{77,11},{88,12}}};
    out=reset;
    r.cameras[3].gain=1.56;
    if (EncodeVrx1154IotExposure(r,out)!=-ENOTSUP || !sentinel(out)) return 3;
    r=input(); r.cameras[2].duration=std::numeric_limits<double>::infinity();
    if (EncodeVrx1154IotExposure(r,out)!=-ERANGE || !sentinel(out)) return 4;
    r=input(); r.cameras[3].gain=std::numeric_limits<double>::quiet_NaN();
    if (EncodeVrx1154IotExposure(r,out)!=-ERANGE || !sentinel(out)) return 5;
    r=input(); r.cameras[3].duration=4.30;
    if (EncodeVrx1154IotExposure(r,out)!=-ERANGE || !sentinel(out)) return 6;
    r=input(); r.cameras[3].gain=30000000;
    if (EncodeVrx1154IotExposure(r,out)!=-ERANGE || !sentinel(out)) return 7;
    r=input(); r.cameras[3].duration=0.0;
    if (EncodeVrx1154IotExposure(r,out)!=-ERANGE || !sentinel(out)) return 8;
    r=input(); r.count=3;
    if (EncodeVrx1154IotExposure(r,out)!=-EINVAL || !sentinel(out)) return 9;
    r=input();
    if (EncodeVrx1154IotExposure(r,std::span(out).first(1))!=-EINVAL || !sentinel(out)) return 10;
    std::puts("PASS paired conversion, unequal pair, infinite/NaN, upper bounds, zero, count, short output, no partial commit");
    return 0;
}