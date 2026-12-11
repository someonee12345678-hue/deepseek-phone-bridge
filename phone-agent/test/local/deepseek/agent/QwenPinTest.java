package local.deepseek.agent;

/**
 * Pin lock for Qwen (Owner, 11 Dec 2026: "make sure it stays on qwen4").
 * If this test has to change, the Owner has to say yes first (AGENTS.md rule 6).
 */
public final class QwenPinTest {
    public static void main(String[] args) {
        check("Qwen4-Max".equals(QwenPin.REQUIRED), "the pin is Qwen4-Max");
        check(QwenPin.isPinned("Qwen4-Max"), "pin by name");
        check(QwenPin.isPinned("qwen4-max"), "pin by id");
        check(QwenPin.isPinned("  QWEN4 MAX "), "pin with spacing");
        for (String other : new String[] {"Qwen3.7-Plus", "Qwen3.8-Max", "Qwen4-Plus", "Qwen4-Turbo",
                "Qwen4.1-Flash", "Qwen4.1-Max", "Qwen4-Max-Preview", "Qwen4-Coder", "", null}) {
            check(!QwenPin.isPinned(other), "not the pin: " + other);
        }
        for (String stored : new String[] {"", "Qwen3.7-Plus", "Qwen4-Plus", "Qwen4.1-Flash", null}) {
            check(QwenPin.REQUIRED.equals(QwenPin.effectivePick(stored)), "pick stays on the pin over " + stored);
        }
        String guard = QwenPin.guardScript();
        check(guard.contains("'" + QwenPin.REQUIRED + "'"), "guard carries the pin");
        check(!guard.contains(QwenPin.PIN_PLACEHOLDER), "guard has no placeholder left");
        check(QwenPin.GUARD_JS.indexOf('\\') < 0, "guard has no backslashes, so the tested text is the shipped text");
        check(QwenPin.pinScript("qwen4-max").contains("const id=\"qwen4-max\""), "pin id passed to the page");
        check(QwenPin.pinScript("a\"b\\c\n").contains("\"a\\\"b\\\\c\\u000a\""), "pin id quoted safely");
        check(QwenPin.pinScript(null).contains("const id=\"\""), "unknown id stays empty");
        System.out.println("Qwen pin checks passed.");
    }

    private static void check(boolean ok, String what) {
        if (!ok) throw new AssertionError("Qwen pin check failed: " + what);
    }
}
