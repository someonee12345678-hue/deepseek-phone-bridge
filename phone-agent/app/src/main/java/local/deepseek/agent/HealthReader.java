package local.deepseek.agent;

import android.content.ContentResolver;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.net.Uri;
import android.provider.DocumentsContract;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Android side of {@link BridgeHealth}: reads the worker's bridge-status.json from the shared
 * folder and joins each request it waits on with this app's saved state for that prompt file.
 */
final class HealthReader {
    /** Written by bridge.py after every GitHub check. Not a .txt file, so it is never taken as a prompt. */
    static final String STATUS_FILE = "bridge-status.json";

    private HealthReader() {}

    static BridgeHealth.Result read(ContentResolver resolver, String tree, SharedPreferences prefs, long now) {
        boolean watching = prefs.getBoolean("watching", false);
        if (tree == null) {
            List<String> lines = new ArrayList<>();
            lines.add("Choose the prompts + replies folder that Termux writes to.");
            return new BridgeHealth.Result(BridgeHealth.RED, "🔴 Bridge problem: no folder chosen.", lines);
        }
        try {
            Uri root = Uri.parse(tree);
            Map<String, Uri> files = list(resolver, root);
            BridgeHealth.Heartbeat hb = null;
            List<BridgeHealth.Request> requests = new ArrayList<>();
            Uri status = files.get(STATUS_FILE);
            if (status != null) {
                JSONObject json = new JSONObject(readText(resolver, status));
                hb = new BridgeHealth.Heartbeat();
                hb.updatedAtMs = millis(json, "updated_at");
                hb.lastOkAtMs = millis(json, "last_ok_at");
                hb.startedAtMs = millis(json, "started_at");
                hb.failureStreak = json.optInt("failure_streak", 0);
                hb.lastError = json.optString("last_error", "");
                Set<String> completed = prefs.getStringSet("completed", Collections.emptySet());
                JSONArray jobs = json.optJSONArray("jobs");
                for (int i = 0; jobs != null && i < jobs.length(); i++) {
                    JSONObject job = jobs.optJSONObject(i);
                    if (job == null) continue;
                    String input = job.optString("input", "");
                    int issue = job.optInt("issue", 0);
                    long placed = millis(job, "placed_at");
                    Uri prompt = files.get(input);
                    if (prompt == null) {
                        requests.add(new BridgeHealth.Request(issue, "missing", placed, 0));
                        continue;
                    }
                    String hash = sha256(input + "\n" + readText(resolver, prompt));
                    String base = input.replaceFirst("(?i)\\.txt$", "") + "_" + hash.substring(0, 8);
                    String state = prefs.getString("state_" + hash, "");
                    if (files.containsKey(base + ".response.txt")) state = "done";
                    else if (completed.contains(hash)) state = "lost";
                    requests.add(new BridgeHealth.Request(issue, state, placed, prefs.getLong("retry_at_" + hash, 0)));
                }
            }
            return BridgeHealth.evaluate(hb, requests, watching, now, ZoneId.systemDefault());
        } catch (Exception e) {
            List<String> lines = new ArrayList<>();
            lines.add("Could not read the shared folder: " + e.getClass().getSimpleName());
            return new BridgeHealth.Result(BridgeHealth.RED, "🔴 Bridge problem: can't read the shared folder.", lines);
        }
    }

    private static long millis(JSONObject json, String key) {
        double seconds = json.optDouble(key, 0);
        return Double.isNaN(seconds) || seconds <= 0 ? 0 : (long) (seconds * 1000);
    }

    private static Map<String, Uri> list(ContentResolver resolver, Uri tree) throws Exception {
        Map<String, Uri> result = new HashMap<>();
        String rootId = DocumentsContract.getTreeDocumentId(tree);
        Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, rootId);
        String[] cols = {DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                DocumentsContract.Document.COLUMN_DISPLAY_NAME, DocumentsContract.Document.COLUMN_MIME_TYPE};
        try (Cursor c = resolver.query(children, cols, null, null, null)) {
            if (c == null) throw new IllegalStateException("Folder query returned no cursor");
            while (c.moveToNext()) {
                String id = c.getString(0), name = c.getString(1), mime = c.getString(2);
                if (name != null && !DocumentsContract.Document.MIME_TYPE_DIR.equals(mime))
                    result.put(name, DocumentsContract.buildDocumentUriUsingTree(tree, id));
            }
        }
        return result;
    }

    private static String readText(ContentResolver resolver, Uri uri) throws Exception {
        StringBuilder b = new StringBuilder();
        try (InputStream in = resolver.openInputStream(uri);
             BufferedReader r = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
            char[] buf = new char[4096];
            int n;
            while ((n = r.read(buf)) > 0) b.append(buf, 0, n);
        }
        return b.toString();
    }

    private static String sha256(String value) throws Exception {
        byte[] bytes = MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
        StringBuilder b = new StringBuilder();
        for (byte x : bytes) b.append(String.format(Locale.ROOT, "%02x", x));
        return b.toString();
    }
}
