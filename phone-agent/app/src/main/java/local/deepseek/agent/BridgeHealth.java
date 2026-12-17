package local.deepseek.agent;

import java.time.Instant;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Turns the Termux bridge worker's heartbeat and this app's own request states into one
 * red / amber / green verdict (bridge #52, 5 Dec 2026: the app looked fine while nothing reached it).
 *
 * Plain Java with no Android classes, so it can be tested off the phone.
 */
final class BridgeHealth {
    static final int GREEN = 0;
    static final int AMBER = 1;
    static final int RED = 2;

    /** The worker writes its heartbeat after every GitHub check: every 20 s, backing off to at most 5 min. */
    static final long STALE_MS = 7 * 60_000L;
    /** Two failed GitHub checks in a row means the bridge cannot connect: red. One is a blip: amber. */
    static final int RED_AFTER_FAILED_CHECKS = 2;
    static final long NOT_STARTED_MS = 2 * 60_000L;
    static final long LONG_ANSWER_MS = 15 * 60_000L;

    static final DateTimeFormatter CLOCK = DateTimeFormatter.ofPattern("HH:mm", Locale.ROOT);

    /** What the worker last wrote to bridge-status.json. Times are epoch milliseconds; 0 = unknown. */
    static final class Heartbeat {
        long updatedAtMs;
        long lastOkAtMs;
        long startedAtMs;
        int failureStreak;
        String lastError = "";
    }

    /** One request the worker is waiting on, joined with this app's state for its prompt file. */
    static final class Request {
        final int issue;
        /**
         * "", processing, retry_wait, uncertain, done (reply file written), lost (marked answered but the
         * reply file is gone), or missing (prompt file not in the folder).
         */
        final String appState;
        final long placedAtMs;
        final long retryAtMs;

        Request(int issue, String appState, long placedAtMs, long retryAtMs) {
            this.issue = issue;
            this.appState = appState == null ? "" : appState;
            this.placedAtMs = placedAtMs;
            this.retryAtMs = retryAtMs;
        }
    }

    static final class Result {
        final int level;
        final String headline;
        final List<String> lines;

        Result(int level, String headline, List<String> lines) {
            this.level = level;
            this.headline = headline;
            this.lines = lines;
        }

        String text() {
            StringBuilder b = new StringBuilder(headline);
            // The headline already repeats the worst line; don't print it twice.
            for (String line : lines) if (!headline.endsWith(line)) b.append('\n').append(line);
            return b.toString();
        }
    }

    private BridgeHealth() {}

    static Result evaluate(Heartbeat hb, List<Request> requests, boolean watching, long now, ZoneId zone) {
        List<String> lines = new ArrayList<>();
        int level = GREEN;
        String worst = null;

        // 1. Is the Termux worker alive, and can it reach GitHub?
        String worker;
        int workerLevel;
        if (hb == null || hb.updatedAtMs <= 0) {
            workerLevel = RED;
            worker = "Bridge worker: no heartbeat. It isn't running, or it's an old version.";
        } else if (now - hb.updatedAtMs > STALE_MS) {
            workerLevel = RED;
            worker = "Bridge worker stopped: last seen " + ago(now - hb.updatedAtMs) + " ago.";
        } else if (hb.failureStreak >= RED_AFTER_FAILED_CHECKS) {
            workerLevel = RED;
            long since = hb.lastOkAtMs > 0 ? hb.lastOkAtMs : hb.startedAtMs;
            worker = "Can't reach GitHub"
                    + (since > 0 ? " for " + ago(now - since) : "")
                    + " (" + hb.failureStreak + " failed checks in a row)."
                    + (hb.lastError.isEmpty() ? "" : " Last error: " + hb.lastError);
        } else if (hb.failureStreak == 1) {
            workerLevel = AMBER;
            worker = "One GitHub check failed; the worker is retrying.";
        } else {
            workerLevel = GREEN;
            worker = "Worker online. GitHub checked " + ago(now - hb.updatedAtMs) + " ago.";
        }
        lines.add(worker);
        if (workerLevel > level) { level = workerLevel; worst = worker; }

        // 2. Is this app taking requests?
        if (!watching) {
            String paused = "This app is paused, so it isn't taking requests.";
            lines.add(paused);
            if (RED > level) { level = RED; worst = paused; }
        }

        // 3. Each request the worker is waiting on.
        for (Request r : requests) {
            long placed = r.placedAtMs > 0 ? r.placedAtMs : now;
            String line;
            int lineLevel;
            switch (r.appState) {
                case "processing":
                case "send_attempted":
                    lineLevel = now - placed > LONG_ANSWER_MS ? AMBER : GREEN;
                    line = "#" + r.issue + ": being answered now (sent " + ago(now - placed) + " ago).";
                    break;
                case "retry_wait":
                    lineLevel = AMBER;
                    line = "#" + r.issue + ": held; it retries by itself at "
                            + CLOCK.format(Instant.ofEpochMilli(Math.max(r.retryAtMs, now)).atZone(zone)) + ".";
                    break;
                case "uncertain":
                    lineLevel = RED;
                    line = "#" + r.issue + ": stuck; automatic retries are used up.";
                    break;
                case "done":
                    lineLevel = GREEN;
                    line = "#" + r.issue + ": answered; the worker posts it to GitHub on its next check.";
                    break;
                case "lost":
                    lineLevel = RED;
                    line = "#" + r.issue + ": marked answered, but its reply file is missing.";
                    break;
                case "missing":
                    lineLevel = RED;
                    line = "#" + r.issue + ": its prompt file is missing from the folder.";
                    break;
                default:
                    if (watching && now - placed > NOT_STARTED_MS) {
                        lineLevel = AMBER;
                        line = "#" + r.issue + ": waiting " + ago(now - placed) + "; this app hasn't started it yet.";
                    } else {
                        lineLevel = GREEN;
                        line = "#" + r.issue + ": queued.";
                    }
            }
            lines.add(line);
            if (lineLevel > level) { level = lineLevel; worst = line; }
        }
        if (requests.isEmpty()) lines.add("No requests waiting.");

        String headline;
        if (level == GREEN) headline = "🟢 Bridge OK";
        else if (level == AMBER) headline = "🟠 Bridge: " + worst;
        else headline = "🔴 Bridge problem: " + worst;
        return new Result(level, headline, lines);
    }

    /** "45 s", "12 min", "3 h 5 min", "2 days". */
    static String ago(long ms) {
        long s = Math.max(0, ms) / 1000;
        if (s < 60) return s + " s";
        long m = s / 60;
        if (m < 60) return m + " min";
        long h = m / 60;
        if (h < 48) return h + " h" + (m % 60 == 0 ? "" : " " + (m % 60) + " min");
        return (h / 24) + " days";
    }
}
