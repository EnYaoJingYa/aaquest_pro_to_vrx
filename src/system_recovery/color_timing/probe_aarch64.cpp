#include "color_clock_exact.h"
extern "C" int verify_color_clock(vrx::VrxColorClock* c, const vrx::QvrColorPair* p, std::array<vrx::VrxColorTiming,2>* out) { return c->Convert(*p, {1000,-2000}, {600000,800000}, 120000, *out); }
