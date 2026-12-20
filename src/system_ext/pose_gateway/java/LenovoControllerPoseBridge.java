package local.vrx.bridge;

import android.os.RemoteException;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.system.Os;
import android.system.StructStat;
import android.util.Log;

import java.io.IOException;
import java.util.Arrays;

/**
 * One hand in the existing Lenovo plugin session. The full path still requires
 * one stable observation. The diagnostic probe used by ControllerPoseGateway
 * bounds a normal ring advance during the prediction call so a valid OEM pose
 * is not turned into EAGAIN.
 */
public final class LenovoControllerPoseBridge {
    static { System.loadLibrary("vrx_controller_pose_bridge"); }

    // S1154 SCTRL publishes at 30 Hz (33.33 ms). Permit one frame crossing
    // the predictor call. Native correlation also checks the ring cursor,
    // both clock brackets and the original 80 ms freshness limit.
    private static final long MAX_OBSERVATION_ADVANCE_NS = 35_000_000L;
    private static final long ADVANCE_LOG_INTERVAL_MS = 1_000L;
    private static final long[] advanceCounts = new long[2];
    private static final long[] lastAdvanceLogMs = new long[2];

    /** The runtime owns reference points and status semantics.
     * Never infer these from the requested prediction time or the connection bit.
     * A recenter, suspend, restart or reconnect must advance generation(). */
    public interface Session {
        long generation();
        long locationFlags(int hand, float rawStatus) throws IOException;
        // Return xyzw + XYZ metres, in the same OpenXR axes and base as the Lenovo head.
        float[] toLenovoSpace(LenovoControllerPrediction.CalibratedPose pose) throws IOException;
    }

    public static final class Head {
        private final float[] pose;
        public final long timeNs, generation, locationFlags;
        public Head(float[] xyzwPosition, long timeNs, long generation, long locationFlags) {
            if (xyzwPosition == null || xyzwPosition.length != 7) throw new IllegalArgumentException("head");
            pose = xyzwPosition.clone();
            this.timeNs = timeNs;
            this.generation = generation;
            this.locationFlags = locationFlags;
        }
    }

    public static final class Sample {
        public final int hand;
        public final long targetNs, measurementNs, generation, locationFlags;
        public final float status, rawQuality, predictionQuality;
        public final float[] grip, aim;
        private Sample(int hand, long target, long capture, long epoch, long flags,
                       float status, float rawQuality, float quality, float[] result) {
            this.hand = hand;
            targetNs = target;
            measurementNs = capture;
            generation = epoch;
            locationFlags = flags;
            this.status = status;
            this.rawQuality = rawQuality;
            predictionQuality = quality;
            grip = Arrays.copyOfRange(result, 0, 7);
            aim = Arrays.copyOfRange(result, 7, 14);
        }
    }

    private final LenovoControllerHost host;
    private final LenovoControllerPrediction prediction;
    private final int id, type, hand;
    private final Session session;
    private final long generation;
    private final long[] identity;

    public LenovoControllerPoseBridge(LenovoControllerHost host, int id, Session session)
            throws RemoteException, IOException {
        this.host = host;
        this.id = id;
        this.session = session;
        generation = session.generation();
        if (generation <= 0) throw new IOException("No active tracking generation");
        type = host.controllerType(id);
        hand = 2 - type; // InputDeviceType is NOT the host's Binder slot.
        try (LenovoControllerHost.VendorPoseChannels channels = host.vendorPoseChannels(id)) {
            identity = identify(channels);
            prediction = new LenovoControllerPrediction(host, id);
        }
    }

    private static long[] identify(LenovoControllerHost.VendorPoseChannels channels) throws IOException {
        if (channels == null) throw new IOException("Missing controller channels");
        try {
            StructStat imu = Os.fstat(channels.imu.getFileDescriptor());
            StructStat pose = Os.fstat(channels.pose.getFileDescriptor());
            return new long[]{imu.st_dev, imu.st_ino, pose.st_dev, pose.st_ino};
        } catch (ErrnoException e) {
            throw new IOException("Cannot identify controller channels", e);
        }
    }

    private long[] observe(LenovoControllerHost.VendorPoseChannels channels) throws IOException {
        long[] raw = new long[7];
        int code = evidence(channels.pose.getFd(), channels.poseBytes, hand, raw);
        if (code != 0) throw new IOException("Controller observation unavailable (" + code + ")");
        return raw;
    }

    private static void copy(float[] pose, float[] destination, int start) throws IOException {
        if (pose == null || pose.length != 7) throw new IOException("Missing calibrated pose");
        System.arraycopy(pose, 0, destination, start, 7);
    }

    /** Both head observations describe the same physical point at one MONOTONIC target.
     * On failure the owner must invalidate this hand; never reuse the previous result. */
    public Sample read(Head quest, Head lenovo, long maxAgeNs) throws IOException, RemoteException {
        if (quest == null || lenovo == null || quest.timeNs <= 0 || maxAgeNs <= 0 ||
                quest.timeNs != lenovo.timeNs || quest.generation != generation ||
                lenovo.generation != generation || session.generation() != generation)
            throw new IOException("Head time or generation mismatch");
        try (LenovoControllerHost.VendorPoseChannels channels = host.vendorPoseChannels(id)) {
            if (!Arrays.equals(identity, identify(channels)) || host.controllerType(id) != type)
                throw new IOException("Controller channels or hand changed");
            long[] raw = observe(channels);
            LenovoControllerPrediction.PoseSample predicted = prediction.read(quest.timeNs);
            long measurement = correlate(raw, observe(channels), maxAgeNs);
            if (measurement <= 0)
                throw new IOException("Controller sample changed or stale clock (" + measurement + ")");
            float status = Float.intBitsToFloat((int) raw[1]);
            float rawQuality = Float.intBitsToFloat((int) raw[2]);
            long flags = session.locationFlags(hand, status);
            float[] poses = new float[28], result = new float[14];
            copy(quest.pose, poses, 0);
            copy(lenovo.pose, poses, 7);
            copy(session.toLenovoSpace(predicted.grip), poses, 14);
            copy(session.toLenovoSpace(predicted.aim), poses, 21);
            long[] metadata = {hand, type, generation, session.generation(), quest.timeNs,
                    lenovo.timeNs, predicted.targetNs, measurement, maxAgeNs, quest.locationFlags,
                    lenovo.locationFlags, flags, host.connected(id) ? 1 : 0};
            int code = resolve(poses, metadata, predicted.quality, result);
            if (code != 0) throw new IOException("Controller alignment rejected (" + code + ")");
            if (generation != session.generation())
                throw new IOException("Controller generation changed during prediction");
            return new Sample(hand, predicted.targetNs, measurement, generation, flags,
                              status, rawQuality, predicted.quality, result);
        }
    }

    private static synchronized void logAdvance(
            int hand, long[] first, long[] last, long measurementNs) {
        long now = SystemClock.elapsedRealtime();
        long count = ++advanceCounts[hand];
        if (count == 1 || count % 1000 == 0
                || now - lastAdvanceLogMs[hand] >= ADVANCE_LOG_INTERVAL_MS) {
            lastAdvanceLogMs[hand] = now;
            Log.i("VrxControllerPoseBridge",
                    "ring window hand=" + hand
                            + " rawCursor=" + first[3]
                            + " endCursor=" + last[3]
                            + " advance_ns=" + (last[0] - first[0])
                            + " measurement_ns=" + measurementNs
                            + " count=" + count);
        }
    }

    /**
     * Package-only observation path for a bounded diagnostic. No synthetic
     * heads, no inferred XR flags, and no pose or raw ring exported.
     */
    static final class LocalProbe {
        private final LenovoControllerHost host;
        private final int slot, type;
        private final long[] identity;
        private final LenovoControllerPrediction prediction;
        private final LenovoControllerHost.VendorPoseChannels channels;

        private static LenovoControllerHost.VendorPoseChannels requireChannels(
                LenovoControllerHost.VendorPoseChannels channels) throws IOException {
            if (channels == null) throw new IOException("Missing controller channels");
            return channels;
        }

        LocalProbe(LenovoControllerHost host, int slot, int type) throws IOException, RemoteException {
            this(host, slot, type, requireChannels(host.vendorPoseChannels(slot)));
        }

        LocalProbe(LenovoControllerHost host, int slot, int type,
                   LenovoControllerHost.VendorPoseChannels channels)
                throws IOException, RemoteException {
            if (type != 1 && type != 2) throw new IOException("Unknown physical controller type");
            this.host = host;
            this.slot = slot;
            this.type = type;
            this.channels = requireChannels(channels);
            identity = identify(this.channels);
            prediction = new LenovoControllerPrediction(host, slot, this.channels);
        }

        static final class Reading {
            int rawCode, endCode;
            int rawCursor;
            long bootNs, measurementNs, targetNs;
            float rawQuality, rawStatus, predictedQuality;
            boolean calibrated;
            IOException predictionError;
            LenovoControllerPrediction.PoseSample sample;
            long endBootNs;
            int endCursor;
        }

        private static boolean valid(LenovoControllerPrediction.CalibratedPose pose) {
            if (pose == null || pose.orientationXyzw.length != 4 || pose.positionMeters.length != 3)
                return false;
            float norm = 0;
            for (float v : pose.orientationXyzw) norm += v * v;
            for (float v : pose.positionMeters) if (!Float.isFinite(v)) return false;
            return Math.abs(norm - 1) < 0.02f;
        }

        Reading read(long maxAgeNs) throws IOException, RemoteException {
            if (maxAgeNs <= 0) throw new IllegalArgumentException("maxAgeNs");
            Reading out = new Reading();
            if (!Arrays.equals(identity, identify(channels)) || host.controllerType(slot) != type)
                throw new IOException("Controller channels or hand changed");
            long[] first = new long[7], last = new long[7];
            int hand = 2 - type;
            out.rawCode = evidence(channels.pose.getFd(), channels.poseBytes, hand, first);
            out.bootNs = first[0];
            out.rawStatus = Float.intBitsToFloat((int) first[1]);
            out.rawQuality = Float.intBitsToFloat((int) first[2]);
            out.rawCursor = (int) first[3];
            // Count real predictor availability independently. Without a
            // matching raw observation this can never count as correlated.
            out.targetNs = System.nanoTime();
            try {
                LenovoControllerPrediction.PoseSample p = prediction.read(out.targetNs);
                out.predictedQuality = p.quality;
                out.calibrated = valid(p.grip) && valid(p.aim);
                out.sample = p;
            } catch (IOException error) {
                out.predictionError = error;
            }
            if (out.rawCode == 0 && out.predictionError == null) {
                out.endCode = evidence(channels.pose.getFd(), channels.poseBytes, hand, last);
                out.endBootNs = last[0];
                out.endCursor = (int) last[3];
                if (out.endCode == 0) {
                    out.measurementNs = correlateWindow(
                            first, last, maxAgeNs, MAX_OBSERVATION_ADVANCE_NS);
                    if (out.measurementNs > 0 && last[0] != first[0]) {
                        logAdvance(hand, first, last, out.measurementNs);
                    }
                }
            }
            if (!host.connected(slot)) throw new IOException("Disconnected during observation");
            return out;
        }
    }

    private static native int evidence(int fd, int bytes, int hand, long[] fields);
    private static native long correlate(long[] first, long[] last, long maxAgeNs);
    private static native long correlateWindow(
            long[] first, long[] last, long maxAgeNs, long maxAdvanceNs);
    private static native int resolve(float[] poses, long[] metadata, float quality, float[] output);
}
