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

    /** Bot access to Termux (6 Dec 2026): the switch and allowed accounts set in this app, plus the runner's log. */
    static final String ACCESS_FILE = "bot-access.json";
    static final String ACCESS_LOG = "bot-access-log.jsonl";
    static final String OWNER_LOGIN = "someonee12345678-hue";

    /** Text of one named file in the shared folder, or null. */
    static String readNamed(ContentResolver resolver, String tree, String name) {
        if (tree == null) return null;
        try {
            Uri file = list(resolver, Uri.parse(tree)).get(name);
            return file == null ? null : readText(resolver, file);
        } catch (Exception e) {
            return null;
        }
    }

    /** A newer Folder Agent build the worker left in the shared folder (6 Dec 2026). */
    static final class Update {
        final long versionCode;
        final String versionName;
        final Uri apk;
        final String sha256;

        Update(long versionCode, String versionName, Uri apk, String sha256) {
            this.versionCode = versionCode;
            this.versionName = versionName;
            this.apk = apk;
            this.sha256 = sha256;
        }
    }

    static final String UPDATE_INFO = "folder-agent-update.json";

    /** The staged update, or null if there is none or it can't be read. */
    static Update readUpdate(ContentResolver resolver, String tree) {
        if (tree == null) return null;
        try {
            Map<String, Uri> files = list(resolver, Uri.parse(tree));
            Uri note = files.get(UPDATE_INFO);
            if (note == null) return null;
            JSONObject json = new JSONObject(readText(resolver, note));
            Uri apk = files.get(json.optString("file", ""));
            if (apk == null) return null;
            return new Update(json.optLong("version_code", 0), json.optString("version_name", "?"),
                    apk, json.optString("sha256", ""));
        } catch (Exception e) {
            return null;
        }
    }

    /** SHA-256 of a file's bytes, hex. */
    static String fileSha256(ContentResolver resolver, Uri uri) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (InputStream in = resolver.openInputStream(uri)) {
            if (in == null) throw new IllegalStateException("cannot open update file");
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) digest.update(buf, 0, n);
        }
        StringBuilder b = new StringBuilder();
        for (byte x : digest.digest()) b.append(String.format(Locale.ROOT, "%02x", x));
        return b.toString();
    }

    private static long millis(JSONObject json, String key) {
        double seconds = json.optDouble(key, 0);
        return Double.isNaN(seconds) || seconds <= 0 ? 0 : (long) (seconds * 1000);
    }

    /** All files in the shared folder by name (used to overwrite bot-access.json in place). */
    static Map<String, Uri> listFiles(ContentResolver resolver, Uri tree) throws Exception {
        return list(resolver, tree);
    }

    /** The name the storage provider actually gave a document, or null. */
    static String displayName(ContentResolver resolver, Uri doc) {
        try (Cursor c = resolver.query(doc, new String[]{DocumentsContract.Document.COLUMN_DISPLAY_NAME}, null, null, null)) {
            return c != null && c.moveToFirst() ? c.getString(0) : null;
        } catch (Exception e) {
            return null;
        }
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
