package local.deepseek.agent;

import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;

/** Off-phone checks for BridgeHealth. Run by test_bridge_health.py with plain javac/java. */
public final class BridgeHealthTest {
    private static final ZoneId ZONE = ZoneId.of("America/Vancouver");
    private static final long NOW = 1_765_000_000_000L;
    private static int failures = 0;

    public static void main(String[] args) {
        noHeartbeatIsRed();
        staleHeartbeatIsRed();
        twoFailedChecksIsRed();
        oneFailedCheckIsAmber();
        healthyIsGreen();
        pausedAppIsRed();
        heldRequestIsAmber();
        stuckRequestIsRed();
        missingPromptIsRed();
        lostReplyIsRed();
        answeredIsGreen();
        sentRequestIsBeingAnswered();
        notStartedTurnsAmberAfterTwoMinutes();
        worstLevelWins();
        agoFormats();
        headlineNotRepeated();
        if (failures > 0) {
            System.out.println(failures + " check(s) failed");
            System.exit(1);
        }
        System.out.println("BridgeHealthTest: all checks passed");
    }

    private static BridgeHealth.Heartbeat beat(long ageMs, int failed) {
        BridgeHealth.Heartbeat hb = new BridgeHealth.Heartbeat();
        hb.updatedAtMs = NOW - ageMs;
        hb.startedAtMs = NOW - 3_600_000L;
        hb.lastOkAtMs = failed == 0 ? hb.updatedAtMs : NOW - 12 * 60_000L;
        hb.failureStreak = failed;
        hb.lastError = failed == 0 ? "" : "TLS handshake timeout";
        return hb;
    }

    private static BridgeHealth.Result run(BridgeHealth.Heartbeat hb, boolean watching, BridgeHealth.Request... reqs) {
        List<BridgeHealth.Request> list = new ArrayList<>();
        for (BridgeHealth.Request r : reqs) list.add(r);
        return BridgeHealth.evaluate(hb, list, watching, NOW, ZONE);
    }

    private static void noHeartbeatIsRed() {
        BridgeHealth.Result r = run(null, true);
        check("no heartbeat is red", r.level == BridgeHealth.RED);
        check("no heartbeat says so", r.headline.contains("no heartbeat"));
    }

    private static void staleHeartbeatIsRed() {
        BridgeHealth.Result r = run(beat(8 * 60_000L, 0), true);
        check("stale heartbeat is red", r.level == BridgeHealth.RED);
        check("stale heartbeat gives age", r.headline.contains("last seen 8 min ago"));
    }

    private static void twoFailedChecksIsRed() {
        BridgeHealth.Result r = run(beat(30_000L, 2), true);
        check("two failed checks is red", r.level == BridgeHealth.RED);
        check("red says can't reach GitHub", r.headline.contains("Can't reach GitHub for 12 min"));
        check("red shows last error", r.headline.contains("TLS handshake timeout"));
    }

    private static void oneFailedCheckIsAmber() {
        check("one failed check is amber", run(beat(30_000L, 1), true).level == BridgeHealth.AMBER);
    }

    private static void healthyIsGreen() {
        BridgeHealth.Result r = run(beat(15_000L, 0), true);
        check("healthy is green", r.level == BridgeHealth.GREEN);
        check("green headline", r.headline.equals("🟢 Bridge OK"));
    }

    private static void pausedAppIsRed() {
        check("paused app is red", run(beat(15_000L, 0), false).level == BridgeHealth.RED);
    }

    private static void heldRequestIsAmber() {
        BridgeHealth.Result r = run(beat(15_000L, 0), true,
                new BridgeHealth.Request(52, "retry_wait", NOW - 60_000L, NOW + 120_000L));
        check("held request is amber", r.level == BridgeHealth.AMBER);
        check("held request names issue", r.headline.contains("#52"));
    }

    private static void stuckRequestIsRed() {
        check("stuck request is red", run(beat(15_000L, 0), true,
                new BridgeHealth.Request(52, "uncertain", NOW - 60_000L, 0)).level == BridgeHealth.RED);
    }

    private static void missingPromptIsRed() {
        check("missing prompt is red", run(beat(15_000L, 0), true,
                new BridgeHealth.Request(49, "missing", NOW - 60_000L, 0)).level == BridgeHealth.RED);
    }

    private static void lostReplyIsRed() {
        check("lost reply is red", run(beat(15_000L, 0), true,
                new BridgeHealth.Request(49, "lost", NOW - 60_000L, 0)).level == BridgeHealth.RED);
    }

    private static void answeredIsGreen() {
        check("answered request is green", run(beat(15_000L, 0), true,
                new BridgeHealth.Request(52, "done", NOW - 60_000L, 0)).level == BridgeHealth.GREEN);
    }

    private static void sentRequestIsBeingAnswered() {
        BridgeHealth.Result r = run(beat(15_000L, 0), true,
                new BridgeHealth.Request(150, "send_attempted", NOW - 60_000L, 0));
        check("sent request is green", r.level == BridgeHealth.GREEN);
        check("sent request is not called unstarted", !String.join("\n", r.lines).contains("hasn't started"));
    }

    private static void notStartedTurnsAmberAfterTwoMinutes() {
        check("new request is green", run(beat(15_000L, 0), true,
                new BridgeHealth.Request(60, "", NOW - 30_000L, 0)).level == BridgeHealth.GREEN);
        check("request not started after 3 min is amber", run(beat(15_000L, 0), true,
                new BridgeHealth.Request(60, "", NOW - 180_000L, 0)).level == BridgeHealth.AMBER);
    }

    private static void worstLevelWins() {
        BridgeHealth.Result r = run(beat(30_000L, 3), true,
                new BridgeHealth.Request(52, "retry_wait", NOW, NOW + 60_000L));
        check("worst level wins", r.level == BridgeHealth.RED);
        check("headline is the red line", r.headline.startsWith("🔴 Bridge problem: Can't reach GitHub"));
    }

    private static void headlineNotRepeated() {
        BridgeHealth.Result r = run(beat(30_000L, 2), true);
        String text = r.text();
        int first = text.indexOf("Can't reach GitHub");
        check("red line shown once", first >= 0 && text.indexOf("Can't reach GitHub", first + 1) < 0);
        check("other lines still shown", text.contains("No requests waiting."));
    }

    private static void agoFormats() {
        check("seconds", BridgeHealth.ago(45_000L).equals("45 s"));
        check("minutes", BridgeHealth.ago(12 * 60_000L).equals("12 min"));
        check("hours", BridgeHealth.ago(185 * 60_000L).equals("3 h 5 min"));
        check("days", BridgeHealth.ago(50 * 3_600_000L).equals("2 days"));
    }

    private static void check(String name, boolean ok) {
        if (!ok) {
            failures++;
            System.out.println("FAIL: " + name);
        }
    }
}
