package vrx.hardware.imutemperature;

import vrx.hardware.imutemperature.TemperatureSample;

@VintfStability
interface IImuTemperature {
    TemperatureSample getLatest();
}
