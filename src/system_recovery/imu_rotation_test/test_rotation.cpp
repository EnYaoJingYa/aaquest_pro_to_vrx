#include "imu_rotation_exact.h"
#include <cstdio>
using namespace vrx;

int main() {
    constexpr Rotation identity{1,0,0,0,1,0,0,0,1};
    constexpr Rotation z90{0,-1,0,1,0,0,0,0,1};
    constexpr Rotation reflection{1,0,0,0,1,0,0,0,-1};
    constexpr Rotation nonunit{2,0,0,0,1,0,0,0,1};
    constexpr Rotation shear{1,0.2,0,0,1,0,0,0,1};
    if (!ProperRotation(identity) || !ProperRotation(z90)) return 1;
    if (ProperRotation(reflection) || ProperRotation(nonunit) || ProperRotation(shear)) return 2;
    auto nonfinite=identity; nonfinite[8]=std::numeric_limits<double>::quiet_NaN();
    if (ProperRotation(nonfinite)) return 3;
    const std::array<double,3> input{3,4,5};
    if (Rotate(identity,input)!=std::array<float,3>{3,4,5}) return 4;
    if (Rotate(z90,input)!=std::array<float,3>{-4,3,5}) return 5;
    double large = static_cast<double>(std::numeric_limits<float>::max()) * 2;
    const auto result=Rotate(identity,{large,1,1});
    if (!std::isnan(result[0]) || result[1]!=1.0f || result[2]!=1.0f) return 6;
    std::puts("PASS identity and 90-degree rotation; reject reflection, shear, scaling, NaN; isolate float overflow");
    return 0;
}
