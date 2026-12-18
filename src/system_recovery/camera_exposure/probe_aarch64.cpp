#include "exposure_exact.h"
extern "C" int verify_exposure_request(const vrx::MetaExposureGainRequest* in, vrx::QvrNativeExposureGain* out, size_t n) { return vrx::EncodeVrx1154IotExposure(*in, std::span(out,n)); }
