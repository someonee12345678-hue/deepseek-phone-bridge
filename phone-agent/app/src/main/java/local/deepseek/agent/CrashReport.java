package local.deepseek.agent;

import java.io.PrintWriter;
import java.io.StringWriter;
import java.time.Instant;
import org.json.JSONException;
import org.json.JSONObject;

final class CrashReport {
    static final int LIMIT = 8000;

    static String cap(String text) {
        if (text == null) return "";
        return text.length() <= LIMIT ? text : text.substring(0, LIMIT - 3) + "...";
    }

    static JSONObject format(String version, long code, Instant time, String thread, Throwable error)
            throws JSONException {
        StringWriter trace = new StringWriter();
        error.printStackTrace(new PrintWriter(trace));
        return new JSONObject().put("versionName", version).put("versionCode", code)
                .put("time", time.toString()).put("thread", thread)
                .put("exception", error.getClass().getName()).put("message", cap(error.getMessage()))
                .put("stack", cap(trace.toString()));
    }
}
