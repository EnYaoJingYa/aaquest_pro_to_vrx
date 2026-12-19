package vrx.hardware.imutemperature;

@VintfStability
parcelable TemperatureSample {
    long sscTicks;
    long receivedMonotonicNs;
    float celsius;
}
