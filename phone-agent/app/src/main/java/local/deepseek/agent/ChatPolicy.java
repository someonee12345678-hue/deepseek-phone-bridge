package local.deepseek.agent;

import java.text.Normalizer;
import java.util.regex.Pattern;

final class ChatPolicy {
    static final long HANDOFF_INTERVAL_MS = 60_000;
    static final long DEEPSEEK_RESUME_AT = 1797484380000L;  // 16 Dec 2026, 21:13 Vancouver; uses the later reading (UTC-8, 17 Dec 05:13 UTC) to be safe

    // Inspect visible site notices, excluding message and composer contents.
    static final String WARNING_CHECK =
            "if([...document.querySelectorAll('[role=alert],[role=status],[role=alertdialog],[class*=toast],[class*=notice],[class*=banner]')]" +
            ".some(n=>n.getClientRects().length&&!n.closest('[data-message-role],[data-message-author-role],.ds-markdown,.chat-assistant,[contenteditable]')" +
            "&&/rate.limit|too many requests|quota|usage limit|limit exceeded|limit reached|limit has been reached|reached your limit|try again later|suspend|restric|unusual activity|captcha|verify (?:that )?you are human|terms of (?:use|service)|server is busy/i.test(n.innerText||'')))return 'SITE_WARNING';";

    private static final Pattern LEGAL_TERMS = Pattern.compile(
            "\\b(?:legal|illegal|laws?|case[\\W_]*law|court(?:room|house|s)?|lawsuits?|litigat\\w*|"
            + "attorneys?|lawyers?|paralegals?|judges?|judicial|jurisprudence|statutes?|statutory|"
            + "plaintiffs?|defendants?|prosecut\\w*|subpoenas?|affidavits?|indictments?|"
            + "legislation|ordinances?|jurisdiction|contracts?|torts?|arbitration|"
            + "legaltech|legalese|civil[\\W_]+rights|criminal[\\W_]+charges|uclrcde|canlii|tribunals?|self[\\W_]*represented)\\b",
            Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CHARACTER_CLASS);

    static boolean containsLegalTerms(String text) {
        return LEGAL_TERMS.matcher(Normalizer.normalize(text, Normalizer.Form.NFKC).replace('_', ' ')).find();
    }

    static long waitMillis(String provider, long lastAttempt, long now) {
        long next = lastAttempt + HANDOFF_INTERVAL_MS;
        if ("DeepSeek".equals(provider)) next = Math.max(next, DEEPSEEK_RESUME_AT);
        return Math.max(0, next - now);
    }

    private ChatPolicy() {}
}
