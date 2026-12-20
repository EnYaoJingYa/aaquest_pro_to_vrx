package local.vrx.bridge;

import android.content.Intent;
import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.os.ParcelFileDescriptor;
import android.os.RemoteException;
import android.os.SharedMemory;
import java.io.IOException;

/** Client for the signed Lenovo controller plugin shipped in VRX 1154. */
public final class LenovoControllerHost implements AutoCloseable {
    public static final String PACKAGE = "com.shadowcreator.apps.schandshankopenxrplugin";
    public static final String DESCRIPTOR = "com.qualcomm.qti.openxr.input.IInputHost";
    private static final String CALLBACK = "com.qualcomm.qti.openxr.input.IInputClient";
    private static final String ACTION = "com.qualcomm.qti.openxr.intent.action.BIND";
    private static final String SERVICE = "com.qualcomm.qti.openxr.input.SnapdragonInputService";
    private static final String HANDSHANK_DESCRIPTOR =
            "com.shadowcreator.service.handshank.aidl.IHandshankService";

    public interface Events {
        void connectionChanged(int deviceId, int state);
        void batteryChanged(int deviceId, int level);
        void recentered();
    }

    private final IBinder remote;
    private final IBinder handshankRemote;
    private final Binder callback;
    // S1154 IClient is a lifetime token. getResult(1) transfers the two
    // shared rings but only connect(IClient) participates in nativeResume.
    private final Binder trackingClient = new Binder(
            "com.shadowcreator.service.handshank.aidl.IClient");
    private boolean tracking;
    private boolean closed;

    IBinder poseOwner() {
        return handshankRemote != null ? handshankRemote : remote;
    }

    synchronized void setTracking(boolean active) throws RemoteException {
        if (tracking == active || handshankRemote == null) return;
        if (closed) throw new IllegalStateException("Closed controller host");
        Parcel request = Parcel.obtain();
        Parcel response = Parcel.obtain();
        try {
            request.writeInterfaceToken(HANDSHANK_DESCRIPTOR);
            request.writeStrongBinder(trackingClient);
            if (!handshankRemote.transact(active ? 2 : 3, request, response, 0)) {
                throw new RemoteException("HandShank client registration unavailable");
            }
            response.readException();
            tracking = active;
            android.util.Log.i("ControllerPoseGateway", "HandShank client active=" + active);
        } finally {
            response.recycle();
            request.recycle();
        }
    }

    public static Intent serviceIntent() {
        return new Intent(ACTION).setClassName(PACKAGE, SERVICE);
    }

    public LenovoControllerHost(IBinder remote, Events events) throws RemoteException {
        this(remote, null, events);
    }

    public LenovoControllerHost(IBinder remote, IBinder handshankRemote, Events events)
            throws RemoteException {
        if (remote == null || !DESCRIPTOR.equals(remote.getInterfaceDescriptor()) || events == null) {
            throw new IllegalArgumentException("Invalid Lenovo controller service or callbacks");
        }
        this.remote = remote;
        if (handshankRemote != null
                && !HANDSHANK_DESCRIPTOR.equals(handshankRemote.getInterfaceDescriptor())) {
            throw new IllegalArgumentException("Invalid Lenovo HandShank service");
        }
        this.handshankRemote = handshankRemote;
        callback = new Binder() {
            @Override
            protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) throws RemoteException {
                if (code == INTERFACE_TRANSACTION) {
                    reply.writeString(CALLBACK);
                    return true;
                }
                if (code < 1 || code > 4) {
                    return super.onTransact(code, data, reply, flags);
                }
                data.enforceInterface(CALLBACK);
                if (code == 4) {
                    events.recentered();
                } else {
                    int deviceId = data.readInt();
                    int value = data.readInt();
                    if (code == 3) {
                        events.batteryChanged(deviceId, value);
                    } else {
                        events.connectionChanged(deviceId, value);
                    }
                }
                if (reply != null) {
                    reply.writeNoException();
                }
                return true;
            }
        };
        call(1, request -> request.writeStrongBinder(callback), response -> null);
    }

    public int deviceCount() throws RemoteException {
        return call(3, request -> {}, Parcel::readInt);
    }

    public boolean connected(int id) throws RemoteException {
        return call(8, request -> request.writeInt(id), response -> response.readInt() != 0);
    }

    /** InputDeviceType is independent of the Binder slot and the Nordic selector. */
    public int controllerType(int id) throws RemoteException {
        return call(6, request -> request.writeInt(id), reply -> {
            if (reply.readInt() == 0) {
                throw new RemoteException("Lenovo controller properties unavailable");
            }
            reply.readString(); // name
            reply.readString(); // model
            reply.readString(); // serial number
            reply.readString(); // manufacturer
            reply.readLong();   // minimum haptic duration
            reply.readByte();   // support position tracking
            int type = reply.readInt();
            reply.readFloat();  // optimal haptic frequency
            boolean predictsOnRuntime = reply.readByte() != 0;
            String predictionLibrary = reply.readString();
            if (!predictsOnRuntime || !"libprediction.so".equals(predictionLibrary)
                    || (type != 1 && type != 2)) {
                throw new RemoteException("Unsupported Lenovo controller predictor");
            }
            return type;
        });
    }

    /** Frequency reported by the installed VRX input device for this hand. */
    public float optimalHapticFrequency(int id) throws RemoteException {
        return call(6, request -> request.writeInt(id), reply -> {
            if (reply.readInt() == 0) {
                throw new RemoteException("Lenovo controller properties unavailable");
            }
            reply.readString(); // name
            reply.readString(); // model
            reply.readString(); // serial number
            reply.readString(); // manufacturer
            reply.readLong();   // minimum haptic duration
            reply.readByte();   // support position tracking
            reply.readInt();    // controller type
            float frequency = reply.readFloat();
            if (!Float.isFinite(frequency) || frequency <= 0) {
                throw new RemoteException("Invalid Lenovo controller haptic frequency");
            }
            return frequency;
        });
    }

    public String predictionLibraryDirectory() throws RemoteException {
        return call(12, request -> {}, Parcel::readString);
    }

    /** The caller owns the returned handle and maps it read-only. */
    public SharedMemory poseMemory(int id) throws RemoteException {
        return memory(4, id);
    }

    /** The caller owns the returned handle and maps it read-only. */
    public SharedMemory eventMemory(int id) throws RemoteException {
        return memory(5, id);
    }

    /** Factory offsets in the plugin's coordinates, before OpenXR conversion. */
    public static final class PoseCalibration {
        public final float[] orientationCorrectionDegrees;
        public final float[] positionOffsetMeters;

        private PoseCalibration(Parcel reply) {
            orientationCorrectionDegrees = readVector(reply);
            positionOffsetMeters = readVector(reply);
        }

        private static float[] readVector(Parcel reply) {
            return new float[] {reply.readFloat(), reply.readFloat(), reply.readFloat()};
        }
    }

    public PoseCalibration gripCalibration(int id) throws RemoteException {
        return poseCalibration(10, id);
    }

    public PoseCalibration aimCalibration(int id) throws RemoteException {
        return poseCalibration(11, id);
    }

    private PoseCalibration poseCalibration(int transaction, int id) throws RemoteException {
        return call(transaction, request -> request.writeInt(id), reply -> {
            if (reply.readInt() == 0) {
                return null;
            }
            PoseCalibration calibration = new PoseCalibration(reply);
            for (float[] components : new float[][] {
                        calibration.orientationCorrectionDegrees, calibration.positionOffsetMeters}) {
                for (float component : components) {
                    if (!Float.isFinite(component)) {
                        throw new RemoteException("Invalid Lenovo controller calibration");
                    }
                }
            }
            return calibration;
        });
    }

    /** Rings supplied to the Lenovo native predictor, in OEM order. */
    public static final class VendorPoseChannels implements AutoCloseable {
        public final ParcelFileDescriptor imu, pose;
        public final int imuBytes = ControllerChannels1154.IMU_BYTES;
        public final int poseBytes = ControllerChannels1154.POSE_BYTES;
        private final ControllerChannels1154<ParcelFileDescriptor> owner;
        private boolean closed;

        private VendorPoseChannels(ControllerChannels1154<ParcelFileDescriptor> owner)
                throws IOException {
            this.owner = owner;
            pose = owner.borrowPoseForPrediction();
            imu = owner.borrowImu();
            if (imu.getFd() < 0 || pose.getFd() < 0 || imu.getFd() == pose.getFd())
                throw new IOException("INVALID_CHANNEL_PAIR");
        }

        private VendorPoseChannels(ParcelFileDescriptor imu, ParcelFileDescriptor pose) {
            owner = null;
            this.imu = imu;
            this.pose = pose;
        }

        static VendorPoseChannels fromHandShank(ParcelFileDescriptor imu, int imuBytes,
                ParcelFileDescriptor pose, int poseBytes) throws IOException {
            boolean transferred = false;
            try {
                if (imu == null || pose == null
                        || imuBytes != ControllerChannels1154.IMU_BYTES
                        || poseBytes != ControllerChannels1154.POSE_BYTES
                        || imu.getFd() < 0 || pose.getFd() < 0
                        || imu.getFd() == pose.getFd()) {
                    throw new IOException("INVALID_HANDSHANK_CHANNEL_PAIR");
                }
                VendorPoseChannels channels = new VendorPoseChannels(imu, pose);
                transferred = true;
                return channels;
            } finally {
                if (!transferred) closeDescriptors(imu, pose);
            }
        }

        @Override public synchronized void close() throws IOException {
            if (closed) return;
            closed = true;
            if (owner != null) owner.close();
            else closeDescriptors(imu, pose);
        }
    }

    /** Returns fresh, owned HandShank descriptors when the original service is bound. */
    public VendorPoseChannels vendorPoseChannels(int id) throws RemoteException, IOException {
        if (handshankRemote != null) return handshankPoseChannels(id);
        ControllerChannels1154<ParcelFileDescriptor> owner = vendorRings(id);
        try {
            return new VendorPoseChannels(owner);
        } catch (IOException | RuntimeException | Error error) {
            try { owner.close(); }
            catch (IOException | RuntimeException cleanup) { error.addSuppressed(cleanup); }
            throw error;
        }
    }

    private ControllerChannels1154<ParcelFileDescriptor> vendorRings(int id)
            throws RemoteException {
        return call(13, request -> request.writeInt(id), reply ->
                ControllerChannels1154.acquire(
                        new ControllerChannels1154.Wire<ParcelFileDescriptor>() {
                            public int available() { return reply.dataAvail(); }
                            public int number() { return reply.readInt(); }
                            public ParcelFileDescriptor descriptor() {
                                return reply.readFileDescriptor();
                            }
                        }));
    }

    private VendorPoseChannels handshankPoseChannels(int id)
            throws RemoteException, IOException {
        Parcel request = Parcel.obtain();
        Parcel response = Parcel.obtain();
        ParcelFileDescriptor imu = null;
        ParcelFileDescriptor pose = null;
        boolean transferred = false;
        try {
            request.writeInterfaceToken(HANDSHANK_DESCRIPTOR);
            request.writeInt(1);
            if (!handshankRemote.transact(1, request, response, 0)) {
                throw new RemoteException("HandShank getResult unavailable");
            }
            response.readException();
            if (response.readInt() == 0) {
                throw new IOException("HandShank getResult returned null");
            }
            int imuBytes = 0;
            int poseBytes = 0;
            if (response.readInt() == 1) {
                imu = response.readFileDescriptor();
                imuBytes = response.readInt();
            }
            if (response.readInt() == 1) {
                pose = response.readFileDescriptor();
                poseBytes = response.readInt();
            }
            response.readString(); // client_so_path
            response.readString(); // version_str
            if (response.dataAvail() != 0) {
                throw new IOException("Unexpected HandShank ResultInfo trailing data");
            }
            VendorPoseChannels channels =
                    VendorPoseChannels.fromHandShank(imu, imuBytes, pose, poseBytes);
            transferred = true;
            return channels;
        } finally {
            if (!transferred) closeDescriptors(imu, pose);
            response.recycle();
            request.recycle();
        }
    }

    private static void closeDescriptors(ParcelFileDescriptor first, ParcelFileDescriptor second)
            throws IOException {
        IOException failure = null;
        try {
            if (first != null) first.close();
        } catch (IOException error) {
            failure = error;
        }
        try {
            if (second != null) second.close();
        } catch (IOException error) {
            if (failure != null) failure.addSuppressed(error);
            else failure = error;
        }
        if (failure != null) throw failure;
    }

    public boolean vibrate(int id, long duration, float frequency, float amplitude) throws RemoteException {
        if (duration <= 0 || !Float.isFinite(frequency) || frequency < 0
                || !Float.isFinite(amplitude) || amplitude < 0 || amplitude > 1) {
            throw new IllegalArgumentException("Invalid controller haptic parameters");
        }
        return call(7, request -> {
            request.writeInt(id);
            request.writeLong(duration);
            request.writeFloat(frequency);
            request.writeFloat(amplitude);
        }, response -> response.readInt() != 0);
    }

    @Override
    public synchronized void close() throws RemoteException {
        if (!closed) {
            try {
                try {
                    setTracking(false);
                } finally {
                    call(2, request -> {}, response -> null);
                }
            } finally {
                closed = true;
            }
        }
    }

    private SharedMemory memory(int code, int id) throws RemoteException {
        return call(code, request -> request.writeInt(id), response ->
                response.readInt() == 0 ? null : SharedMemory.CREATOR.createFromParcel(response));
    }

    private interface Write { void write(Parcel request); }
    private interface Read<T> { T read(Parcel response) throws RemoteException; }

    private synchronized <T> T call(int code, Write write, Read<T> read) throws RemoteException {
        if (closed) {
            throw new IllegalStateException("Lenovo controller service already closed");
        }
        Parcel request = Parcel.obtain();
        Parcel response = Parcel.obtain();
        try {
            request.writeInterfaceToken(DESCRIPTOR);
            write.write(request);
            if (!remote.transact(code, request, response, 0)) {
                throw new RemoteException("Lenovo controller transaction unavailable: " + code);
            }
            response.readException();
            return read.read(response);
        } finally {
            response.recycle();
            request.recycle();
        }
    }
}
