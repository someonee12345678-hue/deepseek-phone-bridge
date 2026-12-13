package local.deepseek.agent;

import android.app.ActivityManager;
import android.app.Application;
import android.app.ApplicationExitInfo;
import android.content.pm.PackageInfo;
import android.net.Uri;
import android.os.Build;
import android.provider.DocumentsContract;
import android.util.AtomicFile;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.HashSet;
import java.util.Set;

public final class AgentApplication extends Application {
    private static final String FILE = "folder-agent-crash.json";

    @Override public void onCreate() {
        super.onCreate();
        try {
            Thread.UncaughtExceptionHandler previous = Thread.getDefaultUncaughtExceptionHandler();
            Thread.setDefaultUncaughtExceptionHandler((thread, error) -> {
                try {
                    PackageInfo info = getPackageManager().getPackageInfo(getPackageName(), 0);
                    save(CrashReport.format(info.versionName, info.versionCode, Instant.now(),
                            thread.getName(), error), null);
                } catch (Throwable ignored) {
                    // Even a failure while reporting an OOM must reach Android.
                } finally {
                    if (previous != null) previous.uncaughtException(thread, error);
                }
            });
            new Thread(() -> {
                JSONArray exits = new JSONArray();
                try {
                    if (Build.VERSION.SDK_INT >= 30) collectExits(exits);
                } catch (Throwable ignored) {}
                try {
                    save(null, exits);
                } catch (Throwable ignored) {}
            }, "exit-history").start();
        } catch (Throwable ignored) {}
    }

    @android.annotation.TargetApi(30)
    private void collectExits(JSONArray exits) throws Exception {
        ActivityManager manager = getSystemService(ActivityManager.class);
        for (ApplicationExitInfo exit : manager.getHistoricalProcessExitReasons(getPackageName(), 0, 5)) {
            String reason;
            switch (exit.getReason()) {
                case ApplicationExitInfo.REASON_CRASH: reason = "CRASH"; break;
                case ApplicationExitInfo.REASON_CRASH_NATIVE: reason = "CRASH_NATIVE"; break;
                case ApplicationExitInfo.REASON_ANR: reason = "ANR"; break;
                case ApplicationExitInfo.REASON_LOW_MEMORY: reason = "LOW_MEMORY"; break;
                default: continue;
            }
            JSONObject item = new JSONObject().put("reason", reason).put("timestamp", exit.getTimestamp())
                    .put("description", CrashReport.cap(exit.getDescription())).put("importance", exit.getImportance());
            exits.put(item);
            try (InputStream in = exit.getTraceInputStream()) {
                if (in == null) continue;
                byte[] bytes = new byte[CrashReport.LIMIT];
                int size = 0;
                while (size < bytes.length) {
                    int count = in.read(bytes, size, bytes.length - size);
                    if (count <= 0) break;
                    size += count;
                }
                // Native tombstones may be binary protobufs.
                if ("CRASH_NATIVE".equals(reason)) {
                    item.put("traceBase64", android.util.Base64.encodeToString(bytes, 0, size, android.util.Base64.NO_WRAP));
                } else {
                    item.put("trace", new String(bytes, 0, size, StandardCharsets.UTF_8));
                }
            } catch (Exception ignored) {}
        }
    }

    // Serialize startup and crash writes. Keep the latest Java crash and recent distinct exits.
    private synchronized void save(JSONObject crash, JSONArray exits) throws Exception {
        AtomicFile local = new AtomicFile(new File(getFilesDir(), FILE));
        JSONObject report = new JSONObject();
        try {
            report = new JSONObject(new String(local.readFully(), StandardCharsets.UTF_8));
        } catch (Exception ignored) {}
        if (crash != null) report.put("crash", crash);
        if (exits != null && exits.length() > 0) {
            JSONArray recent = new JSONArray();
            Set<String> seen = new HashSet<>();
            for (JSONArray source : new JSONArray[]{exits, report.optJSONArray("exits")}) {
                if (source == null) continue;
                for (int i = 0; i < source.length() && recent.length() < 20; i++) {
                    JSONObject item = source.getJSONObject(i);
                    if (seen.add(item.getString("reason") + ":" + item.getLong("timestamp"))) recent.put(item);
                }
            }
            report.put("exits", recent);
        }
        if (report.length() == 0) return;
        byte[] data = report.toString().getBytes(StandardCharsets.UTF_8);
        FileOutputStream stream = local.startWrite();
        try {
            stream.write(data);
            local.finishWrite(stream);
        } catch (Throwable failure) {
            local.failWrite(stream);
            throw failure;
        }
        String shared = getSharedPreferences("agent_state", MODE_PRIVATE).getString("shared_tree", null);
        if (shared == null) return;
        Uri tree = Uri.parse(shared);
        Uri target = HealthReader.listFiles(getContentResolver(), tree).get(FILE);
        if (target == null) {
            Uri parent = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree));
            target = DocumentsContract.createDocument(getContentResolver(), parent, "application/json", FILE);
        }
        if (target == null) return;
        try (OutputStream out = getContentResolver().openOutputStream(target, "wt")) {
            if (out != null) out.write(data);
        }
    }
}
