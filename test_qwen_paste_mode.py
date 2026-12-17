"""Qwen paste mode (Micah, 17 Dec 2026): the Folder Agent never sends to Qwen itself.

A Qwen job shows a handoff with Open Qwen (copies it and shows Qwen in a new chat), Copy, and
Paste reply (saves what Micah copied from Qwen). The JVM can't run the Activity, so this test
reads the app's Java source to keep Qwen jobs off the automatic send path.
"""
import re
import unittest
from pathlib import Path

MAIN = (Path(__file__).resolve().parent / "phone-agent" / "app" / "src" / "main" / "java"
        / "local" / "deepseek" / "agent" / "MainActivity.java")


def method(source: str, name: str) -> str:
    start = re.search(r"\n\s+\S[^\n]*\b" + name + r"\([^)]*\)\s*\{", source)
    assert start, name
    depth, i = 0, start.end() - 1
    while True:
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return source[start.start():i + 1]
        i += 1


class QwenPasteModeTest(unittest.TestCase):
    source = MAIN.read_text(encoding="utf-8")

    def test_qwen_jobs_go_to_the_handoff_before_any_send(self):
        begin = method(self.source, "beginJob")
        handoff = begin.index("showQwenHandoff(job)")
        self.assertLess(handoff, begin.index("openReviewedJob(job)"))
        self.assertIn("PROVIDER_QWEN.equals(provider)", begin[begin.rindex("if", 0, handoff):handoff])

    def test_paste_mode_never_types_into_or_reads_from_qwen(self):
        for name in ("showQwenHandoff", "copyHandoff", "openQwenForPaste", "pasteReply"):
            body = method(self.source, name)
            for banned in ("submitJob", "openReviewedJob", "openJobChat", "readAssistantScript",
                           "readStateScript", "replyTick", "ensureQwenModel"):
                self.assertNotIn(banned, body, f"{name} must not call {banned}")
        scripts = re.findall(r"evaluateJavascript\((\w+)", method(self.source, "openQwenForPaste"))
        self.assertEqual(sorted(set(scripts)), ["EMPTY_CHAT_SCRIPT", "QWEN_NEW_CHAT_SCRIPT"])

    def test_handoff_keeps_the_character_cap(self):
        self.assertIn("QWEN_PASTE_MAX_CHARS = 36_000", self.source)
        self.assertIn("job.prompt.length() > QWEN_PASTE_MAX_CHARS", method(self.source, "showQwenHandoff"))


    def test_open_qwen_keeps_the_other_page_full_size(self):
        body = method(self.source, "openQwenForPaste")
        self.assertIn("viewMode = 0;", body)
        self.assertNotIn("viewMode = index + 1", body)


class StallWatchdogTest(unittest.TestCase):
    """17 Dec 2026: DeepSeek sat on #150 for 50 minutes with no reply and no timeout."""
    source = MAIN.read_text(encoding="utf-8")

    def test_health_refresh_runs_the_stall_check(self):
        self.assertIn("slot.checkStall(now)", method(self.source, "showHealth"))

    def test_stall_check_spares_jobs_waiting_on_micah_and_frees_the_slot(self):
        body = method(self.source, "checkStall")
        self.assertIn("if (waitingForPaste()) return;", body)
        self.assertIn("resendOnce(job", body)
        self.assertIn("holdForRetry(job", body)
        self.assertIn("jobStartedAt = System.currentTimeMillis()", method(self.source, "beginJob"))

    def test_a_request_sent_before_a_restart_is_sent_again(self):
        self.assertIn('"send_attempted".equals(value)', method(self.source, "recoverInterrupted"))


class NoReplyResendTest(unittest.TestCase):
    """17 Dec 2026: #150 and #151 were sent, got no finished reply, and were stopped for good."""
    source = MAIN.read_text(encoding="utf-8")

    def test_reply_timeout_sends_once_more_instead_of_stopping(self):
        body = method(self.source, "checkReply")
        self.assertIn("resendOnce(job", body)
        self.assertNotIn("stopJob(job", body.split("responseTicks > 600")[1].split("return;")[0])

    def test_resend_happens_once_and_waits_for_pacing(self):
        body = method(self.source, "resendOnce")
        self.assertIn('getBoolean("resent_" + job.hash, false)', body)
        self.assertIn("stopJob(job", body)
        self.assertIn('"retry_wait"', body)
        self.assertNotIn("openJobChat", body)

    def test_older_no_reply_stops_get_the_same_one_resend(self):
        body = method(self.source, "recoverNoReply")
        self.assertIn('"blocked".equals(entry.getValue())', body)
        self.assertIn("noReplyReason(note)", body)
        self.assertIn('"resent_" + hash', body)
        self.assertIn("recoverNoReply()", method(self.source, "startWatching"))
        for reason in ("Timed out waiting for a finished reply", "Incomplete reply: timed out",
                       "No finished reply from"):
            self.assertIn(reason, self.source)


class PageOffScreenTest(unittest.TestCase):
    """17 Dec 2026: #151 timed out twice while DeepSeek's page was off screen or shrunk behind Qwen."""
    source = MAIN.read_text(encoding="utf-8")

    def test_reply_clock_runs_only_while_the_page_can_update(self):
        body = method(self.source, "checkReply")
        self.assertIn("pageCanUpdate()", body)
        self.assertLess(body.index("pageCanUpdate()"), body.index("responseTicks++"))
        self.assertIn("jobStartedAt += 1200", body)
        self.assertLess(body.index("responseTicks++"), body.index("responseTicks > 600"))
        can = method(self.source, "pageCanUpdate")
        self.assertIn("inForeground", can)
        self.assertIn("web.getHeight() > 1", can)

    def test_foreground_follows_the_activity(self):
        self.assertIn("inForeground = true;", method(self.source, "onResume"))
        self.assertIn("inForeground = false;", method(self.source, "onPause"))

    def test_a_page_waiting_for_a_reply_is_never_shrunk(self):
        body = method(self.source, "applyViewMode")
        self.assertIn("slot.busy && !slot.waitingForPaste()", body)
        self.assertIn("|| working", body)
        self.assertIn("applyViewMode()", method(self.source, "refreshStatus"))

    def test_older_no_reply_stops_get_one_more_send_once(self):
        body = method(self.source, "recoverNoReply")
        self.assertIn('"recovered_080_" + hash', body)
        self.assertNotIn('getBoolean("resent_" + hash', body)
        self.assertIn('"recovered_080_" + job.hash', method(self.source, "resendOnce"))


class DeepSeekNoReviewTapTest(unittest.TestCase):
    """17 Dec 2026, Micah: jobs started by the server's triggers need no confirm tap."""
    source = MAIN.read_text(encoding="utf-8")

    def test_no_review_dialog_but_the_legal_check_stays(self):
        body = method(self.source, "beginJob")
        self.assertNotIn("Review DeepSeek prompt", self.source)
        self.assertNotIn("reviewDialog", self.source)
        self.assertIn("ChatPolicy.containsLegalTerms(job.name", body)
        legal = body.index("containsLegalTerms")
        self.assertLess(legal, body.rindex("openReviewedJob(job)"))
        self.assertIn("stopJob(job, \"DeepSeek cannot receive legal content", body)


if __name__ == "__main__":
    unittest.main()
