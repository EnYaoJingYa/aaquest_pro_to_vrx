package local.vrx.bridge;

import java.io.Closeable;
import java.io.IOException;

/** A single owner for the fixed 1154 [IMU,pose] response. No native binding here.
 * On the session thread only. Borrowers must finish before the owner closes.
 * Presence and declared length are not proof of a mapped or fresh measurement.
 */
final class ControllerChannels1154<T extends Closeable> implements Closeable {
    static final int IMU_BYTES = 512008, POSE_BYTES = 27208;
    enum State { NULL_ARRAY, EMPTY_ARRAY, NO_FDS, IMU_ONLY, POSE_ONLY, PAIR }
    interface Wire<T> {
        int available();
        int number();
        T descriptor();
    }

    private T imu, pose;
    private boolean closed;
    private State state;
    private ControllerChannels1154() {}
    State state() { return state; }

    T borrowImu() throws IOException {
        if (closed) throw new IOException("CHANNELS_CLOSED");
        if (imu == null) throw new IOException("IMU_NOT_READY:" + state);
        return imu;
    }

    T borrowPoseForPrediction() throws IOException {
        if (closed) throw new IOException("CHANNELS_CLOSED");
        if (state != State.PAIR) throw new IOException("POSE_NOT_READY:" + state);
        return pose;
    }

    private static int number(Wire<?> wire) {
        if (wire.available() < 4) throw new IllegalArgumentException("TRUNCATED_INT");
        return wire.number();
    }

    private static boolean present(Wire<?> wire) {
        int mark = number(wire);
        if (mark != 0 && mark != 1) throw new IllegalArgumentException("INVALID_PRESENCE");
        return mark == 1;
    }

    // The outer typed-array element and the inner vendor FD have independent markers.
    // Missing descriptors have no trailing length. Never infer the other slot's role.
    private void slot(Wire<T> wire, boolean first) {
        if (!present(wire) || !present(wire)) return;
        T fd = wire.descriptor();
        if (fd == null) throw new IllegalArgumentException("MISSING_DESCRIPTOR");
        if (first) imu = fd;
        else {
            if (fd == imu) throw new IllegalArgumentException("DUPLICATE_DESCRIPTOR");
            pose = fd;
        }
        if (number(wire) != (first ? IMU_BYTES : POSE_BYTES))
            throw new IllegalArgumentException(first ? "IMU_LENGTH" : "POSE_LENGTH");
    }

    static <T extends Closeable> ControllerChannels1154<T> acquire(Wire<T> wire) {
        ControllerChannels1154<T> owner = new ControllerChannels1154<>();
        try {
            int count = number(wire);
            if (count == -1) owner.state = State.NULL_ARRAY;
            else if (count == 0) owner.state = State.EMPTY_ARRAY;
            else {
                if (count != 2) throw new IllegalArgumentException("UNEXPECTED_COUNT");
                owner.slot(wire, true);
                owner.slot(wire, false);
                owner.state = owner.imu == null
                        ? (owner.pose == null ? State.NO_FDS : State.POSE_ONLY)
                        : (owner.pose == null ? State.IMU_ONLY : State.PAIR);
            }
            if (wire.available() != 0) throw new IllegalArgumentException("TRAILING_DATA");
            return owner;
        } catch (RuntimeException | Error error) {
            try { owner.close(); }
            catch (IOException | RuntimeException cleanup) { error.addSuppressed(cleanup); }
            throw error;
        }
    }

    @Override public void close() throws IOException {
        if (closed) return;
        closed = true;
        T left = imu, right = pose;
        imu = pose = null;
        // Both descriptors are released even if the first close throws.
        try (T second = right; T first = left) { /* ownership ends here */ }
    }
}
