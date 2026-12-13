package local.deepseek.agent;

import android.content.SharedPreferences;
import java.lang.reflect.Proxy;
import java.time.Instant;
import java.util.HashMap;
import java.util.Map;
import org.json.JSONArray;
import org.json.JSONObject;

// Run with Android's org.json implementation before the SDK stub jar on the JVM classpath.
public final class CrashRecoveryTest {
    private static void check(boolean passed) {
        if (!passed) throw new AssertionError();
    }

    private static SharedPreferences preferences(Map<String, Object> values) {
        return (SharedPreferences) Proxy.newProxyInstance(CrashRecoveryTest.class.getClassLoader(),
                new Class<?>[]{SharedPreferences.class, SharedPreferences.Editor.class},
                (proxy, method, args) -> {
                    switch (method.getName()) {
                        case "edit": return proxy;
                        case "putString": values.put((String) args[0], args[1]); return proxy;
                        case "apply": return null;
                        case "getString":
                        case "getLong":
                        case "getBoolean": return values.getOrDefault(args[0], args[1]);
                        default: throw new AssertionError(method);
                    }
                });
    }

    public static void main(String[] args) throws Exception {
        long now = Instant.parse("2026-12-13T18:00:00Z").toEpochMilli();
        JSONObject state = new JSONObject();
        check(MainActivity.pacingWindow("Qwen", state, now).nextAt == now);
        state.put("sends", new JSONArray().put(now / 1000));
        check(MainActivity.pacingWindow("Qwen", state, now).nextAt > now);
        state.put("warnings", new JSONArray().put("bad").put(new JSONObject().put("date", "invalid")));
        check(MainActivity.pacingWindow("Qwen", state, now).count == 1);

        Map<String, Object> saved = new HashMap<>();
        saved.put("pacing_Qwen", "{bad");
        saved.put("site_paused_Qwen", true);
        saved.put("last_send_Qwen", now);
        JSONObject fresh = MainActivity.pacingState(preferences(saved), "Qwen");
        check(fresh.getJSONArray("warnings").length() == 0);
        check(fresh.getJSONArray("sends").length() == 1);
        check(!fresh.getString("paused").isEmpty());
        check(saved.get("qwen_events").toString().contains("Qwen pacing record unreadable"));
        check(saved.get("pacing_Qwen").equals(fresh.toString()));

        Throwable error = new IllegalStateException("outer", new IllegalArgumentException("inner"));
        JSONObject crash = new JSONObject(CrashReport.format("0.7.5", 42, Instant.EPOCH, "main", error).toString());
        check(crash.getString("versionName").equals("0.7.5") && crash.getInt("versionCode") == 42);
        check(crash.getString("time").equals("1970-01-01T00:00:00Z"));
        check(crash.getString("thread").equals("main"));
        check(crash.getString("exception").equals("java.lang.IllegalStateException"));
        check(crash.getString("message").equals("outer"));
        check(crash.getString("stack").contains("Caused by: java.lang.IllegalArgumentException: inner"));
        JSONObject large = CrashReport.format("0.7.5", 42, Instant.EPOCH, "main",
                new Exception("x".repeat(9000)));
        check(large.getString("stack").length() == 8000);
    }
}
