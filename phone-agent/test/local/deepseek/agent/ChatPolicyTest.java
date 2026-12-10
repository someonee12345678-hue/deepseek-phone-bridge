package local.deepseek.agent;

import java.time.OffsetDateTime;

public final class ChatPolicyTest {
    public static void main(String[] args) {
        long resume = OffsetDateTime.parse("2026-12-16T21:13:00-08:00").toInstant().toEpochMilli();
        check(ChatPolicy.waitMillis("DeepSeek", 0, resume - 1) == 1, "DeepSeek before suspension expires");
        check(ChatPolicy.waitMillis("DeepSeek", 0, resume) == 0, "DeepSeek at suspension expiry");
        check(ChatPolicy.waitMillis("Qwen", 0, resume - 1) == 0, "Qwen is independent of suspension");
        check(ChatPolicy.waitMillis("Claude", resume, resume + 59_999) == 1, "persisted send is paced");
        check(ChatPolicy.waitMillis("Claude", resume, resume + 60_000) == 0, "send exactly one minute later");
        check(ChatPolicy.containsLegalTerms("Write a fictional COURTROOM scene."), "fictional court content");
        check(ChatPolicy.containsLegalTerms("src/case_law_index.py"), "legal file path");
        check(ChatPolicy.containsLegalTerms("Draft a ＣＯＮＴＲＡＣＴ"), "Unicode normalization");
        check(ChatPolicy.containsLegalTerms("Target: someonee12345678-hue/uclrcde"), "legal engine repo");
        check(ChatPolicy.containsLegalTerms("Search CanLII for a tribunal decision"), "CanLII and tribunal");
        check(!ChatPolicy.containsLegalTerms("Explain the input folder watcher."), "ordinary prompt");
    }

    private static void check(boolean condition, String description) {
        if (!condition) throw new AssertionError(description);
    }
}
