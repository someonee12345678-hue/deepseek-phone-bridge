package local.deepseek.agent;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * After the phone restarts, or after this app is updated, resume watching by itself if it was
 * watching before (5 Dec 2026: Micah should not have to tap anything; bridge #52 was cut off by an update).
 */
public final class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        String action = intent == null ? null : intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action) && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) return;
        if (!context.getSharedPreferences("agent_state", Context.MODE_PRIVATE).getBoolean("watching", false)) return;
        String when = Intent.ACTION_BOOT_COMPLETED.equals(action) ? "phone restart" : "app update";
        try {
            context.startForegroundService(new Intent(context, WatchService.class));
            WatchService.recordStop(context, "Watching resumed by itself after " + when);
        } catch (RuntimeException e) {
            WatchService.recordStop(context, "Could not resume watching after " + when + ": "
                    + e.getClass().getSimpleName());
        }
    }
}
