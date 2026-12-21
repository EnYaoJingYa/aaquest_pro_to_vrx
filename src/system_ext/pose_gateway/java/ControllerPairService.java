package local.vrx.bridge;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.os.IBinder;

/** Exposes pairing actions only. Quest owns input and tracking even if this UI exits. */
public final class ControllerPairService extends Service {
    private static final String CHANNEL = "vrx_controller_pose_gateway";
    private static final int NOTIFICATION = 0x5652;
    private final ControllerPairActivity.Watcher pairing = new ControllerPairActivity.Watcher();

    @Override public void onCreate() {
        super.onCreate();
        NotificationManager notifications = getSystemService(NotificationManager.class);
        notifications.createNotificationChannel(new NotificationChannel(
                CHANNEL, "VRX Controller Bridge", NotificationManager.IMPORTANCE_LOW));
        Notification notification = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(android.R.drawable.stat_notify_sync_noanim)
                .setContentTitle("Lenovo VRX")
                .setContentText("手柄配对与连接状态 · Controllers")
                .setContentIntent(ControllerPairActivity.entry(this))
                .setOngoing(true)
                .build();
        startForeground(NOTIFICATION, notification);
        pairing.start(this);
    }

    @Override public void onDestroy() {
        pairing.close();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        return START_NOT_STICKY;
    }
}
