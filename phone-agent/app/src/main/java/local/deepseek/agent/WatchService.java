package local.deepseek.agent;

import android.app.Notification;
import android.content.Context;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.provider.DocumentsContract;
import android.provider.Settings;
import android.util.Log;
import java.io.*;
import java.lang.ref.WeakReference;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;

/** Owns folder discovery independently of the chatbot Activity. */
public final class WatchService extends Service {
    private static final String CHANNEL_ID = "folder_watcher";
    private static final int NOTIFICATION_ID = 4101;

    private static final String PROMPT_CHANNEL = "folder_prompt_ready";
    private static final int PROMPT_ID = 4102;
    // Bridge health (5 Dec 2026): the watcher notification shows red / amber / green, and a
    // separate alert pops up once each time the bridge turns red, so a dead bridge never looks fine.
    private static final String PROBLEM_CHANNEL = "bridge_problem";
    private static final int PROBLEM_ID = 4103;
    private static final long HEALTH_CHECK_MS = 15_000L;
    // Bot access to Termux (6 Dec 2026): a notification each time the runner grants a bot access, with its reason.
    private static final String ACCESS_CHANNEL = "bot_access";
    private static final int ACCESS_ID = 4104;
    private static final int WAITING_ID = 4105;
    private int lastHealthLevel = -1;
    private String lastHealthText = "";
    private static WeakReference<MainActivity> activity = new WeakReference<>(null);
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final java.util.concurrent.ExecutorService scanner =
            java.util.concurrent.Executors.newSingleThreadExecutor();
    private String alertedHash;
    private String lastScanError;
    private String stopReason = "Android stopped the folder service";
    private boolean started;
    private boolean scanScheduled;

    static final class Job {
        final String name, hash, prompt, provider;
        Job(String name, String hash, String prompt, String provider) {
            this.name = name;
            this.hash = hash;
            this.prompt = prompt;
            this.provider = provider;
        }
    }

    private static final class Document {
        final Uri uri;
        final String name;
        Document(Uri uri, String name) { this.uri = uri; this.name = name; }
    }

    static void attach(MainActivity current) { activity = new WeakReference<>(current); }
    static void detach(MainActivity current) {
        if (activity.get() == current) activity.clear();
    }

    static synchronized void recordStop(Context context, String reason) {
        try (FileOutputStream out = context.openFileOutput("watch-status.log", Context.MODE_APPEND)) {
            out.write((Instant.now() + " " + reason + "\n").getBytes(StandardCharsets.UTF_8));
        } catch (IOException e) {
            Log.w("FolderWatcher", "Could not write watcher status", e);
        }
    }

    private SharedPreferences state() { return getSharedPreferences("agent_state", MODE_PRIVATE); }

    @Override public void onCreate() {
        super.onCreate();
        createNotificationChannel();
        startForeground(NOTIFICATION_ID, buildNotification(null));
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (!state().getBoolean("watching", false)) {
            stopReason = "Watching is paused";
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!started) {
            if (state().getBoolean("service_running", false)) {
                recordStop(this, "Previous service ended without a shutdown callback; cause unknown");
            }
            state().edit().putBoolean("service_running", true).commit();
            started = true;
            // Started by itself (phone restart or app update) with no screen open: queue any request
            // that was cut off, so it is sent again without anyone opening the app (5 Dec 2026).
            if (activity.get() == null) {
                int requeued = requeueInterrupted(state(), System.currentTimeMillis());
                if (requeued > 0) recordStop(this, requeued + " interrupted request(s) queued to send again");
            }
        }
        if (!scanScheduled) {
            scanScheduled = true;
            handler.post(scan);
            handler.post(healthCheck);
        }
        return START_STICKY;
    }

    private final Runnable scan = new Runnable() {
        @Override public void run() {
            if (!state().getBoolean("watching", false)) {
                stopReason = "Watching was paused";
                stopSelf();
                return;
            }
            MainActivity current = activity.get();
            if (current != null && !current.canAcceptAnyJob()) {
                handler.postDelayed(this, 4000);
                return;
            }
            String folder = state().getString("shared_tree", null);
            // Two chatbots can run at once (9 Dec 2026): look for a prompt for each free one, first
            // chatbot first. Prompts with no PHONE-CHAT-PROVIDER line go to the first chatbot only.
            String providers = MainActivity.activeProviders(state());
            String first = providers.split(",")[0];
            List<String> free = new ArrayList<>();
            SharedPreferences prefs = state();
            for (String name : providers.split(",")) {
                try {
                    if (!prefs.getBoolean("site_paused_" + name, false)
                            && MainActivity.pacingWaitMillis(prefs, name, System.currentTimeMillis()) == 0
                            && (current == null || current.canAcceptJob(name))) free.add(name);
                } catch (RuntimeException badState) {
                    MainActivity.recordEvent(prefs, "Scan skipped " + name + " (pause/pacing "
                            + badState.getClass().getSimpleName() + ")");
                }
            }
            scanner.execute(() -> {
                Job candidate = null;
                String failure = null;
                try {
                    for (String name : free) {
                        candidate = findNextJob(folder, name, name.equals(first));
                        if (candidate != null) break;
                    }
                }
                catch (Exception e) { failure = "Folder scan interrupted: " + e.getClass().getSimpleName(); }
                Job job = candidate;
                String reason = failure;
                handler.post(() -> {
                    if (scanner.isShutdown() || !state().getBoolean("watching", false)) return;
                    if (reason != null && !reason.equals(lastScanError)) recordStop(WatchService.this, reason);
                    lastScanError = reason;
                    if (reason == null && java.util.Objects.equals(folder, state().getString("shared_tree", null))
                            && providers.equals(MainActivity.activeProviders(state()))) dispatch(job);
                    handler.removeCallbacks(scan);
                    handler.postDelayed(scan, 4000);
                });
            });
        }
    };

    private final Runnable healthCheck = new Runnable() {
        @Override public void run() {
            String folder = state().getString("shared_tree", null);
            try {
                scanner.execute(() -> {
                    BridgeHealth.Result result = HealthReader.read(getContentResolver(), folder, state(),
                            System.currentTimeMillis());
                    String accessLog = HealthReader.readNamed(getContentResolver(), folder, HealthReader.ACCESS_LOG);
                    handler.post(() -> { showHealth(result); notifyAccess(accessLog); });
                });
            } catch (java.util.concurrent.RejectedExecutionException ignored) {
                return;
            }
            handler.postDelayed(this, HEALTH_CHECK_MS);
        }
    };

    private void showHealth(BridgeHealth.Result result) {
        if (scanner.isShutdown()) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) return;
        String text = result.text();
        if (!text.equals(lastHealthText)) {
            lastHealthText = text;
            manager.notify(NOTIFICATION_ID, buildNotification(result));
        }
        if (result.level == BridgeHealth.RED && lastHealthLevel != BridgeHealth.RED) {
            recordStop(this, "Health turned red: " + result.headline);
            manager.notify(PROBLEM_ID, new Notification.Builder(this, PROBLEM_CHANNEL)
                    .setSmallIcon(android.R.drawable.stat_notify_error)
                    .setContentTitle(result.headline)
                    .setContentText(result.lines.isEmpty() ? "" : result.lines.get(0))
                    .setStyle(new Notification.BigTextStyle().bigText(text))
                    .setColor(0xFFB71C1C)
                    .setContentIntent(openPendingIntent())
                    .setAutoCancel(true).build());
        } else if (result.level != BridgeHealth.RED && lastHealthLevel == BridgeHealth.RED) {
            recordStop(this, "Health recovered: " + result.headline);
            manager.cancel(PROBLEM_ID);
        }
        lastHealthLevel = result.level;
    }

    /** Notify once for every "granted" event newer than the last one shown. */
    private void notifyAccess(String logText) {
        if (logText == null || scanner.isShutdown()) return;
        long seen = state().getLong("last_access_seen", 0);
        long newest = seen;
        for (String raw : logText.split("\n")) {
            try {
                org.json.JSONObject e = new org.json.JSONObject(raw);
                long t = (long) (e.optDouble("time", 0) * 1000);
                if (t <= seen) continue;
                newest = Math.max(newest, t);
                if (seen == 0 || !"granted".equals(e.optString("event"))) continue;  // first run: don't replay history
                NotificationManager manager = getSystemService(NotificationManager.class);
                if (manager == null) continue;
                String title = "Bot using Termux: " + e.optString("author", "?");
                String text = e.optString("why", "") + " (issue #" + e.optInt("issue") + ")";
                manager.notify(ACCESS_ID + (int) (t % 1000), new Notification.Builder(this, ACCESS_CHANNEL)
                        .setSmallIcon(android.R.drawable.ic_dialog_info)
                        .setContentTitle(title)
                        .setContentText(text)
                        .setStyle(new Notification.BigTextStyle().bigText(text))
                        .setContentIntent(openPendingIntent())
                        .setAutoCancel(true).build());
            } catch (Exception ignored) {
                // skip a half-written line
            }
        }
        if (newest != seen) state().edit().putLong("last_access_seen", newest == 0 ? 1 : newest).apply();
        else if (seen == 0) state().edit().putLong("last_access_seen", 1).apply();
    }

    private void dispatch(Job job) {
        MainActivity current = activity.get();
        if (current != null && job != null && !current.canAcceptJob(job.provider)) return;
        if (job != null && !isEligible(state(), job.hash)) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (job == null || current != null) {
            alertedHash = null;
            manager.cancel(PROMPT_ID);
            if (job != null) current.acceptJob(job);
        } else if (!job.hash.equals(alertedHash)) {
            alertedHash = job.hash;
            if (Settings.canDrawOverlays(WatchService.this)) {
                try { startActivity(openActivity()); }
                catch (RuntimeException e) {
                    recordStop(WatchService.this, "Automatic reopening failed: " + e.getClass().getSimpleName());
                }
            }
            // Android may silently decline a launch. Give the Activity
            // time to attach, then leave a notification if it did not.
            handler.postDelayed(() -> {
                if (activity.get() == null && job.hash.equals(alertedHash)
                        && state().getBoolean("watching", false)) {
                    if (!manager.areNotificationsEnabled()) {
                        recordStop(WatchService.this, "Prompt waiting; notifications disabled and Activity unavailable");
                    }
                    manager.notify(PROMPT_ID, new Notification.Builder(WatchService.this, PROMPT_CHANNEL)
                            .setSmallIcon(android.R.drawable.stat_notify_sync_noanim)
                            .setContentTitle("Prompt ready — tap to run")
                            .setContentText("Open Chatbot Folder Agent to process the waiting prompt.")
                            .setContentIntent(openPendingIntent())
                            .setAutoCancel(true).build());
                }
            }, Settings.canDrawOverlays(WatchService.this) ? 3000 : 0);
        }
    }

    /** Turn requests left "processing" or "uncertain" into retries due now. Returns how many. */
    static int requeueInterrupted(SharedPreferences prefs, long now) {
        SharedPreferences.Editor edit = prefs.edit();
        int count = 0;
        for (java.util.Map.Entry<String, ?> entry : prefs.getAll().entrySet()) {
            Object value = entry.getValue();
            if (!entry.getKey().startsWith("state_")
                    || !("processing".equals(value) || "uncertain".equals(value))) continue;
            String hash = entry.getKey().substring("state_".length());
            edit.putString(entry.getKey(), "retry_wait").putLong("retry_at_" + hash, now);
            count++;
        }
        if (count > 0) edit.commit();
        return count;
    }

    /** New prompts, and held prompts whose automatic retry time has come, may be sent. */
    static boolean isEligible(SharedPreferences prefs, String hash) {
        String state = prefs.getString("state_" + hash, "");
        if (state.isEmpty()) return true;
        return "retry_wait".equals(state)
                && prefs.getLong("retry_at_" + hash, Long.MAX_VALUE) <= System.currentTimeMillis();
    }

    private Job findNextJob(String folder, String provider, boolean takesUnmarked) throws Exception {
        SharedPreferences prefs = state();
        if (folder == null) throw new IOException("Folder not selected");
        List<Document> documents = listDocuments(Uri.parse(folder));
        Set<String> names = new HashSet<>();
        for (Document document : documents) names.add(document.name);
        Set<String> completed = prefs.getStringSet("completed", java.util.Collections.emptySet());
        for (Document document : documents) {
            String lower = document.name.toLowerCase(Locale.ROOT);
            if (!lower.endsWith(".txt") || lower.endsWith(".response.txt") || lower.startsWith(".")
                    || lower.matches("gh-issue-[0-9]+_[a-f0-9]{8}\\.rejected[0-9]+\\.txt")) continue;
            String prompt = readText(document.uri);
            if (prompt.trim().isEmpty()) continue;
            String hash = sha256(document.name + "\n" + prompt);
            if (completed.contains(hash) || !isEligible(prefs, hash)) continue;
            String response = document.name.substring(0, document.name.length() - 4)
                    + "_" + hash.substring(0, 8) + ".response.txt";
            if (names.contains(response)) continue;
            String header = "PHONE-CHAT-PROVIDER: ";
            if (prompt.startsWith(header)) {
                int end = prompt.indexOf('\n');
                if (end < 0 || !provider.equals(prompt.substring(header.length(), end).trim())) continue;
                prompt = prompt.substring(end + 1).replaceFirst("\\A\\s*\\n", "");
            } else if (!takesUnmarked) {
                continue;
            }
            if (!prompt.trim().isEmpty()) return new Job(document.name, hash, prompt, provider);
        }
        return null;
    }

    private List<Document> listDocuments(Uri tree) throws Exception {
        List<Document> result = new ArrayList<>();
        String rootId = DocumentsContract.getTreeDocumentId(tree);
        Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, rootId);
        String[] cols = {DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME, DocumentsContract.Document.COLUMN_MIME_TYPE};
        try (Cursor c = getContentResolver().query(children, cols, null, null, null)) {
            if (c == null) throw new IOException("Folder query returned no cursor");
            while (c.moveToNext()) {
                String id = c.getString(0), name = c.getString(1), mime = c.getString(2);
                if (name != null && !DocumentsContract.Document.MIME_TYPE_DIR.equals(mime))
                    result.add(new Document(DocumentsContract.buildDocumentUriUsingTree(tree, id), name));
            }
        }
        return result;
    }

    private String readText(Uri uri) throws Exception {
        StringBuilder b = new StringBuilder();
        try (InputStream in = getContentResolver().openInputStream(uri); BufferedReader r = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
            char[] buf = new char[4096]; int n; while ((n = r.read(buf)) > 0) b.append(buf, 0, n);
        }
        return b.toString();
    }

    private static String sha256(String value) throws Exception {
        byte[] bytes = MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
        StringBuilder b = new StringBuilder(); for (byte x : bytes) b.append(String.format(Locale.ROOT, "%02x", x)); return b.toString();
    }

    @Override public void onDestroy() {
        scanner.shutdownNow();
        handler.removeCallbacksAndMessages(null);
        getSystemService(NotificationManager.class).cancel(PROMPT_ID);
        recordStop(this, stopReason);
        if (started) state().edit().putBoolean("service_running", false).commit();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    "Folder watcher",
                    NotificationManager.IMPORTANCE_LOW);
            channel.setDescription("Shows when the chatbot folder watcher is active.");
            NotificationManager manager = getSystemService(NotificationManager.class);
            if (manager != null) {
                manager.createNotificationChannel(channel);
                manager.createNotificationChannel(new NotificationChannel(
                        PROMPT_CHANNEL, "Prompts waiting", NotificationManager.IMPORTANCE_HIGH));
                manager.createNotificationChannel(new NotificationChannel(
                        PROBLEM_CHANNEL, "Bridge problems", NotificationManager.IMPORTANCE_HIGH));
                manager.createNotificationChannel(new NotificationChannel(
                        ACCESS_CHANNEL, "Bot access to Termux", NotificationManager.IMPORTANCE_DEFAULT));
            }
        }
    }

    /** Qwen paste mode (17 Dec 2026): a handoff is waiting for Micah to copy into Qwen. */
    static void notifyHandoffReady(Context context, String name) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null) return;
        Intent open = new Intent(context, MainActivity.class).setFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        manager.notify(PROMPT_ID, new Notification.Builder(context, PROMPT_CHANNEL)
                .setSmallIcon(android.R.drawable.stat_notify_sync_noanim)
                .setContentTitle("Qwen handoff ready to paste")
                .setContentText("Tap, then Open Qwen: " + name)
                .setContentIntent(PendingIntent.getActivity(context, 1, open,
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE))
                .setAutoCancel(true).build());
    }

    static void notifyReplyWaiting(Context context, String provider, String name) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null) return;
        Intent open = new Intent(context, MainActivity.class).setFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        manager.notify(WAITING_ID, new Notification.Builder(context, PROMPT_CHANNEL)
                .setSmallIcon(android.R.drawable.stat_notify_sync_noanim)
                .setContentTitle(provider + " reply waiting")
                .setContentText("Open the Folder Agent so it can read the reply: " + name)
                .setContentIntent(PendingIntent.getActivity(context, 2, open,
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE))
                .setAutoCancel(true).build());
    }

    private Intent openActivity() {
        Intent openApp = new Intent(this, MainActivity.class);
        openApp.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_CLEAR_TOP
                | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        return openApp;
    }

    private PendingIntent openPendingIntent() {
        return PendingIntent.getActivity(
                this,
                0,
                openActivity(),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

    }

    private Notification buildNotification(BridgeHealth.Result health) {
        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);
        if (health != null) {
            builder.setStyle(new Notification.BigTextStyle().bigText(health.text()))
                    .setColor(health.level == BridgeHealth.RED ? 0xFFB71C1C
                            : health.level == BridgeHealth.AMBER ? 0xFFE65100 : 0xFF1B5E20);
        }
        return builder
                .setSmallIcon(health != null && health.level == BridgeHealth.RED
                        ? android.R.drawable.stat_notify_error : android.R.drawable.stat_notify_sync_noanim)
                .setContentTitle(health == null ? "Chatbot Folder Agent is watching" : health.headline)
                .setContentText(health == null || health.lines.isEmpty()
                        ? "Tap to reopen the chatbot and resume folder processing." : health.lines.get(0))
                .setContentIntent(openPendingIntent())
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setCategory(Notification.CATEGORY_SERVICE)
                .build();
    }
}
