package local.deepseek.agent;

import java.math.BigInteger;
import java.text.Normalizer;
import java.time.DateTimeException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.List;
import java.util.Locale;
import java.util.regex.Pattern;

final class ChatPolicy {
    static final String[] SETTINGS = {"min_gap_minutes", "per_hour", "per_day"};
    private static final int[] DEFAULTS = {5, 6, 30};
    private static final int[] MAXIMUMS = {120, 30, 200};
    static final ZoneId ZONE = pacingZone("America/Vancouver");
    static final DateTimeFormatter CLOCK = DateTimeFormatter.ofPattern("HH:mm", Locale.ROOT);
    // 19 Dec 2026: held again until the Owner turns DeepSeek back on (his rule, 18 Dec: no DeepSeek until
    // the fix is built and tested). 1 Jan 2100 means "until changed". Same instant as bridge.DEEPSEEK_RESUME_AT.
    // Must never be lower than bridge.DEEPSEEK_RESUME_AT * 1000, so the app is never laxer than the bridge.
    static final long DEEPSEEK_RESUME_AT = 4102444800000L;

    /** True while DeepSeek is held: the app neither opens DeepSeek nor sends to it. */
    static boolean deepSeekHeld(long now) {
        return now < DEEPSEEK_RESUME_AT;
    }

    // Inspect visible site notices, excluding message and composer contents.
    static final String WARNING_CHECK =
            "const siteNotice=[...document.querySelectorAll('[role=alert],[role=status],[role=alertdialog],[class*=toast],[class*=notice],[class*=banner]')]" +
            ".find(n=>n.getClientRects().length&&!n.closest('[data-message-role],[data-message-author-role],.ds-markdown,.chat-assistant,[contenteditable]')" +
            "&&/rate.limit|too many requests|quota|usage limit|limit exceeded|limit reached|limit has been reached|reached your limit|try again later|suspend|restric|unusual activity|captcha|verify (?:that )?you are human|terms of (?:use|service)|server is busy/i.test(n.innerText||''));if(siteNotice)return 'SITE_WARNING:'+siteNotice.innerText.trim().slice(0,300);";

    private static final Pattern LEGAL_TERMS = Pattern.compile(
            "\\b(?:legal|illegal|laws?|case[\\W_]*law|court(?:room|house|s)?|lawsuits?|litigat\\w*|"
            + "attorneys?|lawyers?|paralegals?|judges?|judicial|jurisprudence|statutes?|statutory|"
            + "plaintiffs?|defendants?|prosecut\\w*|subpoenas?|affidavits?|indictments?|"
            + "legislation|ordinances?|jurisdiction|contracts?|torts?|arbitration|"
            + "legaltech|legalese|civil[\\W_]+rights|criminal[\\W_]+charges|uclrcde|canlii|tribunals?|self[\\W_]*represented)\\b",
            Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE);

    static boolean containsLegalTerms(String text) {
        return LEGAL_TERMS.matcher(Normalizer.normalize(text, Normalizer.Form.NFKC).replace('_', ' ')).find();
    }

    static ZoneId pacingZone(String id) {
        try {
            return ZoneId.of(id);
        } catch (DateTimeException ignored) {
            return ZoneOffset.ofHours(-8);
        }
    }

    static int setting(int index, String raw) {
        try {
            BigInteger value = new BigInteger(raw.trim());
            return value.max(BigInteger.ONE).min(BigInteger.valueOf(MAXIMUMS[index])).intValue();
        } catch (NumberFormatException ignored) {
            return DEFAULTS[index];
        }
    }

    static LocalDate day(long now, ZoneId zone) {
        return Instant.ofEpochMilli(now).atZone(zone).toLocalDate();
    }

    static final class Window {
        final int count;
        final int cap;
        final long nextAt;

        Window(int count, int cap, long nextAt) {
            this.count = count;
            this.cap = cap;
            this.nextAt = nextAt;
        }

        String text(String provider, long now, ZoneId zone, String warning) {
            String text = provider + " " + count + "/" + cap + " today";
            if (!warning.isEmpty()) return text + " · paused: " + warning;
            if (nextAt <= now) return text;
            return text + " · next " + CLOCK.format(Instant.ofEpochMilli(nextAt).atZone(zone));
        }
    }

    // Sends are stored in chronological order. A clean calendar day restores one slot.
    static Window window(String provider, List<Long> sends, int gap, int hourly, int daily,
                         LocalDate warningDay, int warningCount, long now, ZoneId zone) {
        LocalDate today = day(now, zone);
        long midnight = today.atStartOfDay(zone).toInstant().toEpochMilli();
        long days = warningDay == null ? 0 : ChronoUnit.DAYS.between(warningDay, today);
        int cap = days > 0 ? (int) Math.min(daily, Math.max(1, warningCount * 4 / 5) + days - 1) : daily;
        long next = "DeepSeek".equals(provider) ? Math.max(now, DEEPSEEK_RESUME_AT) : now;
        int count = 0;
        int inHour = 0;
        for (int i = sends.size() - 1; i >= 0; i--) {
            long send = sends.get(i);
            if (send >= midnight) count++;
            if (send > now - 3_600_000 && ++inHour == hourly) next = Math.max(next, send + 3_600_000);
        }
        if (!sends.isEmpty()) next = Math.max(next, sends.get(sends.size() - 1) + gap * 60_000L);
        if (count >= cap) next = Math.max(next, today.plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli());
        return new Window(count, cap, next);
    }

    private ChatPolicy() {}
}
