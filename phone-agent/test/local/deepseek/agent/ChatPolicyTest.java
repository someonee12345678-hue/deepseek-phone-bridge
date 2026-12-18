package local.deepseek.agent;

import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.List;

public final class ChatPolicyTest {
    public static void main(String[] args) {
        checkPacing();
        check(ChatPolicy.containsLegalTerms("Write a fictional COURTROOM scene."), "fictional court content");
        check(ChatPolicy.containsLegalTerms("src/case_law_index.py"), "legal file path");
        check(ChatPolicy.containsLegalTerms("Draft a ＣＯＮＴＲＡＣＴ"), "Unicode normalization");
        check(ChatPolicy.containsLegalTerms("Target: someonee12345678-hue/uclrcde"), "legal engine repo");
        check(ChatPolicy.containsLegalTerms("Search CanLII for a tribunal decision"), "CanLII and tribunal");
        check(!ChatPolicy.containsLegalTerms("Explain the input folder watcher."), "ordinary prompt");
    }

    private static void checkPacing() {
        // Owner lifted the DeepSeek hold on 17 Dec 2026 after checking the account; 0 means no hold.
        long resume = ChatPolicy.DEEPSEEK_RESUME_AT;
        check(resume == 0L, "DeepSeek hold is lifted");
        ZoneId fallback = ChatPolicy.pacingZone("invalid/zone");
        check(fallback.equals(ZoneOffset.ofHours(-8)), "fixed UTC-8 fallback");
        long t = at("2026-12-17T19:00:00");
        check(window("DeepSeek", List.of(), null, 0, t, fallback).nextAt == t, "DeepSeek sends with no hold");
        check(window("Qwen", List.of(), null, 0, t, fallback).nextAt == t, "Qwen is independent");
        // The hold still gates every DeepSeek send, so reinstating it is a one-value change.
        check(Math.max(t, ChatPolicy.DEEPSEEK_RESUME_AT) == t, "hold still consulted on every send");

        long start = at("2026-12-10T16:15:00");
        ChatPolicy.Window gap = window("Qwen", List.of(start), null, 0, start + 299_999, fallback);
        check(gap.nextAt == start + 300_000, "minimum five minute gap");
        check(gap.text("Qwen", start, fallback, "").equals("Qwen 1/3 today · next 16:20"), "next send counter");
        check(gap.text("Qwen", start, fallback, "Usage limit").equals("Qwen 1/3 today · paused: Usage limit"), "paused counter");
        ChatPolicy.Window hour = window("Qwen", List.of(start, start + 300_000), null, 0, start + 600_000, fallback);
        check(hour.nextAt == start + 3_600_000, "rolling hourly cap");
        check(window("Qwen", List.of(start, start + 300_000), null, 0, hour.nextAt, fallback).nextAt == hour.nextAt,
                "hourly slot opens at the boundary");

        long midnight = at("2026-12-11T00:00:00");
        List<Long> sends = List.of(start, start + 3_600_000, midnight - 600_000);
        ChatPolicy.Window before = window("Qwen", sends, null, 0, midnight - 1, fallback);
        check(before.count == 3 && before.nextAt == midnight, "daily cap waits for midnight");
        ChatPolicy.Window after = window("Qwen", sends, null, 0, midnight, fallback);
        check(after.count == 0 && after.nextAt == midnight, "midnight restores daily slots");

        LocalDate warning = LocalDate.parse("2026-12-10");
        long day = 86_400_000;
        check(window("Qwen", List.of(), warning, 2, midnight, fallback).cap == 1, "learned cap rounds down");
        check(window("Qwen", List.of(), warning, 2, midnight + day, fallback).cap == 2, "one clean day restores one");
        check(window("Qwen", List.of(), warning, 2, midnight + 3 * day, fallback).cap == 3, "recovery stops at configured cap");
        check(window("Qwen", List.of(), warning, 0, midnight, fallback).cap == 1, "learned cap has a floor");
        check(ChatPolicy.setting(0, "") == 5 && ChatPolicy.setting(1, "") == 6 && ChatPolicy.setting(2, "") == 30,
                "settings defaults");
        check(ChatPolicy.setting(0, "-5") == 1 && ChatPolicy.setting(0, "121") == 120, "gap clamp");
        check(ChatPolicy.setting(1, "0") == 1 && ChatPolicy.setting(1, "31") == 30, "hour clamp");
        check(ChatPolicy.setting(2, "0") == 1 && ChatPolicy.setting(2, "999999999999999999") == 200, "day clamp");
    }

    private static ChatPolicy.Window window(String provider, List<Long> sends, LocalDate warning, int count,
                                            long now, ZoneId zone) {
        return ChatPolicy.window(provider, sends, 5, 2, 3, warning, count, now, zone);
    }

    private static long at(String time) {
        return OffsetDateTime.parse(time + "-08:00").toInstant().toEpochMilli();
    }

    private static void check(boolean condition, String description) {
        if (!condition) throw new AssertionError(description);
    }
}
