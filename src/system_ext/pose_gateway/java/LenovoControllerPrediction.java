package local.vrx.bridge;

import android.os.RemoteException;
import java.io.IOException;

/** Predicted controller, grip and aim poses from the installed Lenovo plugin. */
public final class LenovoControllerPrediction {
    static {
        System.loadLibrary("vrx_controller_prediction");
    }

    private final LenovoControllerHost host;
    private final int id;
    private final int type;
    private final LocalPoseOffset gripOffset;
    private final LocalPoseOffset aimOffset;

    public LenovoControllerPrediction(LenovoControllerHost host, int id)
            throws RemoteException, IOException {
        this.host = host;
        this.id = id;
        type = host.controllerType(id);
        gripOffset = requireOffset(host.gripCalibration(id), "grip");
        aimOffset = requireOffset(host.aimCalibration(id), "aim");
        String directory = host.predictionLibraryDirectory();
        if (directory == null || !directory.startsWith("/")) {
            throw new IOException("Lenovo predictor directory unavailable");
        }
        try (LenovoControllerHost.VendorPoseChannels channels = host.vendorPoseChannels(id)) {
            if (channels == null) {
                throw new IOException("Lenovo controller pose and IMU rings unavailable");
            }
            int status = nativeBind(host.poseOwner(), directory, type, channels.imu.getFd(), channels.imuBytes,
                    channels.pose.getFd(), channels.poseBytes);
            if (status != 0) {
                throw new IOException("Lenovo predictor initialization failed (" + status + ")");
            }
        }
    }

    /** Reuses the caller-owned shared-memory descriptors for the session. */
    public LenovoControllerPrediction(LenovoControllerHost host, int id,
                                      LenovoControllerHost.VendorPoseChannels channels)
            throws RemoteException, IOException {
        this.host = host;
        this.id = id;
        type = host.controllerType(id);
        gripOffset = requireOffset(host.gripCalibration(id), "grip");
        aimOffset = requireOffset(host.aimCalibration(id), "aim");
        String directory = host.predictionLibraryDirectory();
        if (directory == null || !directory.startsWith("/")) {
            throw new IOException("Lenovo predictor directory unavailable");
        }
        if (channels == null) {
            throw new IOException("Lenovo controller pose and IMU rings unavailable");
        }
        int status = nativeBind(host.poseOwner(), directory, type, channels.imu.getFd(), channels.imuBytes,
                channels.pose.getFd(), channels.poseBytes);
        if (status != 0) {
            throw new IOException("Lenovo predictor initialization failed (" + status + ")");
        }
    }

    /** Samples the controller at a CLOCK_MONOTONIC target in nanoseconds. */
    public PoseSample read(long targetNs) throws RemoteException, IOException {
        if (!host.connected(id)) {
            throw new IOException("Lenovo controller is disconnected");
        }
        float[] sample = new float[20];
        int status = nativeRead(type, targetNs, sample);
        if (status != 0) {
            throw new IOException("Lenovo controller pose unavailable (" + status + ")");
        }
        if (!host.connected(id)) {
            throw new IOException("Lenovo controller disconnected during prediction");
        }
        return new PoseSample(targetNs, sample, gripOffset, aimOffset);
    }

    private static LocalPoseOffset requireOffset(LenovoControllerHost.PoseCalibration calibration,
            String kind) throws IOException {
        if (calibration == null) {
            throw new IOException("Lenovo " + kind + " calibration unavailable");
        }
        return new LocalPoseOffset(calibration.orientationCorrectionDegrees,
                calibration.positionOffsetMeters);
    }

    public static final class CalibratedPose {
        public final float[] orientationXyzw;
        public final float[] positionMeters;

        private CalibratedPose(float[] orientationXyzw, float[] positionMeters) {
            this.orientationXyzw = orientationXyzw;
            this.positionMeters = positionMeters;
        }
    }

    public static final class PoseSample {
        public final long targetNs;
        public final float[] orientationXyzw;
        public final float[] positionMeters;
        public final float[] linearVelocity;
        public final float[] angularVelocity;
        public final float[] linearAcceleration;
        public final float[] angularAcceleration;
        public final float quality;
        public final CalibratedPose grip;
        public final CalibratedPose aim;

        private PoseSample(long targetNs, float[] sample, LocalPoseOffset gripOffset,
                LocalPoseOffset aimOffset) {
            this.targetNs = targetNs;
            orientationXyzw = new float[] {sample[0], sample[1], sample[2], sample[3]};
            positionMeters = new float[] {sample[4], sample[5], sample[6]};
            linearVelocity = new float[] {sample[7], sample[8], sample[9]};
            angularVelocity = new float[] {sample[10], sample[11], sample[12]};
            linearAcceleration = new float[] {sample[13], sample[14], sample[15]};
            angularAcceleration = new float[] {sample[16], sample[17], sample[18]};
            quality = sample[19];
            grip = gripOffset.apply(orientationXyzw, positionMeters);
            aim = aimOffset.apply(orientationXyzw, positionMeters);
        }
    }

    static final class LocalPoseOffset {
        private final float[] orientation;
        private final float[] position;

        LocalPoseOffset(float[] degrees, float[] meters) {
            double halfX = Math.toRadians(degrees[0]) * 0.5;
            double halfY = Math.toRadians(degrees[1]) * 0.5;
            double halfZ = Math.toRadians(degrees[2]) * 0.5;
            float[] x = {(float) Math.sin(halfX), 0, 0, (float) Math.cos(halfX)};
            float[] y = {0, (float) Math.sin(halfY), 0, (float) Math.cos(halfY)};
            float[] z = {0, 0, (float) Math.sin(halfZ), (float) Math.cos(halfZ)};
            // The Lenovo consumer builds Rx * Ry * Rz in column-vector order.
            orientation = multiply(multiply(x, y), z);
            position = meters.clone();
        }

        CalibratedPose apply(float[] worldFromController, float[] controllerPosition) {
            float[] rotation = normalized(worldFromController);
            float[] targetOrientation = normalized(multiply(rotation, orientation));
            float[] conjugate = {-rotation[0], -rotation[1], -rotation[2], rotation[3]};
            float[] local = {position[0], position[1], position[2], 0};
            float[] offset = multiply(multiply(rotation, local), conjugate);
            return new CalibratedPose(targetOrientation, new float[] {
                controllerPosition[0] + offset[0], controllerPosition[1] + offset[1],
                controllerPosition[2] + offset[2],
            });
        }

        private static float[] normalized(float[] value) {
            double x = value[0];
            double y = value[1];
            double z = value[2];
            double w = value[3];
            double length = Math.sqrt(x * x + y * y + z * z + w * w);
            return new float[] {(float) (x / length), (float) (y / length),
                    (float) (z / length), (float) (w / length)};
        }

        private static float[] multiply(float[] a, float[] b) {
            return new float[] {
                a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
                a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
                a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
                a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2],
            };
        }
    }

    private static native int nativeBind(Object owner, String directory, int type, int imuFd, int imuBytes,
            int poseFd, int poseBytes);
    private static native int nativeRead(int type, long targetNs, float[] output);
}
