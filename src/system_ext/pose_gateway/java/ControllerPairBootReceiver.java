package local.vrx.bridge;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Starts pairing notifications after the user-unlocked boot completes. */
public final class ControllerPairBootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        if (!Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) return;
        context.startForegroundService(new Intent(context, ControllerPairService.class));
    }
}
