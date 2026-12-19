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

    def test_reply_timeout_goes_through_the_no_resend_path(self):
        body = method(self.source, "checkReply")
        self.assertIn("resendOnce(job", body)
        self.assertNotIn("stopJob(job", body.split("responseTicks > 600")[1].split("return;")[0])

    def test_a_stalled_job_is_stopped_never_sent_again(self):
        """17 Dec 2026, after the suspension: no path sends a job a second time by itself."""
        body = method(self.source, "resendOnce")
        self.assertIn("stopJob(job", body)
        self.assertNotIn('"retry_wait"', body)
        self.assertNotIn('putBoolean("resent_" + job.hash, true)', body)
        self.assertNotIn("openJobChat", body)

    def test_no_automatic_retry_schedule_remains(self):
        self.assertNotIn("AUTO_RETRY_DELAYS_MS", self.source)
        self.assertNotIn("SLOW_RETRY_LIMIT", self.source)
        self.assertNotIn("SLOW_RETRY_MS", self.source)
        body = method(self.source, "holdForRetry")
        self.assertNotIn('"retry_wait"', body)
        self.assertIn("never sends a job again by itself", body)

    def test_start_up_never_requeues_old_jobs(self):
        """0.8.0 swept every blocked job to retry_wait at start-up; that is what fired a backlog."""
        body = method(self.source, "recoverNoReply")
        self.assertIn("return 0;", body)
        self.assertNotIn('"retry_wait"', body)
        self.assertNotIn('"resent_" + hash', body)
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

    def test_start_up_recovery_is_disabled(self):
        body = method(self.source, "recoverNoReply")
        self.assertNotIn('"recovered_080_" + hash', body)
        self.assertNotIn("DocumentsContract.deleteDocument", body)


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


class PasteCheckTest(unittest.TestCase):
    """0.8.1 (18 Dec 2026): jobs 538-540 got the wrong clipboard text ("UCLRCDE tests" and a chat
    message) as their replies. Paste reply now keeps a code job waiting unless the copied text is a
    code answer, and shows Micah what was copied."""
    source = MAIN.read_text(encoding="utf-8")
    watch = (MAIN.parent / "WatchService.java").read_text(encoding="utf-8")

    @staticmethod
    def looks_like_code(text: str) -> bool:
        # Same tests as MainActivity.looksLikeCodeAnswer.
        return ("```" in text or "~~~" in text or re.search(r"(?m)^\s*FILE:\s*\S", text) is not None
                or "<<<<<<< SEARCH" in text or "diff --git" in text
                or re.search(r"(?m)^--- (a/|/dev/null)", text) is not None)

    def test_paste_checks_code_jobs_before_saving(self):
        body = method(self.source, "pasteReply")
        check = body.index("asksForCode(job) && !looksLikeCodeAnswer(text)")
        self.assertLess(check, body.index("finishJob(text)"))
        self.assertIn("showWrongPaste(text)", body[check:body.index("finishJob(text)")])
        self.assertIn("return;", body[check:body.index("finishJob(text)")])

    def test_wrong_paste_shows_what_was_copied_and_does_not_finish(self):
        body = method(self.source, "showWrongPaste")
        self.assertIn("text.substring(0, 160)", body)
        self.assertIn("text.length()", body)
        self.assertNotIn("finishJob", body)

    def test_code_requests_cover_every_bridge_format(self):
        body = method(self.source, "asksForCode")
        for phrase in ("Reply with whole files.", "Reply with edit blocks only.", "outside the diff block."):
            self.assertIn(phrase, body)
        bridge = (Path(__file__).resolve().parent / "bridge.py").read_text(encoding="utf-8")
        self.assertIn('"Reply with whole files.', bridge)
        self.assertIn('"Reply with edit blocks only.', bridge)

    def test_code_answer_tokens_match_the_java_check(self):
        body = method(self.source, "looksLikeCodeAnswer")
        for token in ('"```"', '"~~~"', "FILE:", '"<<<<<<< SEARCH"', '"diff --git"', "--- (a/|/dev/null)"):
            self.assertIn(token, body)

    def test_the_wrong_pastes_are_refused_and_real_answers_pass(self):
        self.assertFalse(self.looks_like_code("UCLRCDE tests"))
        self.assertFalse(self.looks_like_code(
            "Got it. DeepSeek jobs will start from the server triggers, with no confirm tap."))
        self.assertTrue(self.looks_like_code("FILE: src/a.py\n```python\nprint(1)\n```"))
        self.assertTrue(self.looks_like_code("FILE: a.py\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE"))
        self.assertTrue(self.looks_like_code("diff --git a/x b/x\n--- a/x\n+++ b/x"))

    def test_long_hidden_wait_notifies_once(self):
        body = method(self.source, "checkReply")
        self.assertIn("hiddenTicks == HIDDEN_NOTICE_TICKS", body)
        self.assertIn("WatchService.notifyReplyWaiting(", body)
        self.assertRegex(self.source, r"HIDDEN_NOTICE_TICKS = 500;")
        self.assertIn("static void notifyReplyWaiting(", self.watch)
        self.assertIn("WAITING_ID = 4105", self.watch)

    def test_version_bumped(self):
        gradle = (MAIN.parents[6] / "build.gradle").read_text(encoding="utf-8")
        self.assertGreaterEqual(int(re.search(r"versionCode (\d+)", gradle).group(1)), 49)


class DeepSeekHoldTest(unittest.TestCase):
    """The app must never let DeepSeek work through earlier than the bridge does.

    The hold is 0 while the Owner has DeepSeek running (17 Dec 2026). The fixed 24 Dec floor that
    used to be asserted here is gone with it; what must never break is the pairing, so a hold
    reinstated on the server can never be undercut by a stale app, in either direction.
    """

    def test_app_lock_is_not_earlier_than_the_bridge_lock(self):
        policy = (MAIN.parent / "ChatPolicy.java").read_text(encoding="utf-8")
        app = int(re.search(r"DEEPSEEK_RESUME_AT = (\d+)L;", policy).group(1))
        bridge = (Path(__file__).resolve().parent / "bridge.py").read_text(encoding="utf-8")
        server = int(re.search(r"^DEEPSEEK_RESUME_AT = (\d+)", bridge, re.M).group(1))
        self.assertGreaterEqual(app, server * 1000)

    def test_the_hold_mechanism_is_still_wired_up_even_at_zero(self):
        """A hold of 0 must not mean the hold was deleted. Both sides still consult it."""
        bridge = (Path(__file__).resolve().parent / "bridge.py").read_text(encoding="utf-8")
        self.assertIn("DEEPSEEK_RESUME_AT if provider == \"DeepSeek\" else now", bridge)
        self.assertIn("provider == \"DeepSeek\" and now < DEEPSEEK_RESUME_AT", bridge)

    def test_app_pacing_uses_the_lock_for_every_deepseek_send(self):
        policy = (MAIN.parent / "ChatPolicy.java").read_text(encoding="utf-8")
        self.assertIn('"DeepSeek".equals(provider) ? Math.max(now, DEEPSEEK_RESUME_AT) : now', policy)


class DeepSeekOffAndPasteTapTest(unittest.TestCase):
    """19 Dec 2026: Micah saw DeepSeek running while it is off, and a card name from his clipboard was
    saved as Qwen's reply 5 seconds after a handoff popped up."""
    source = MAIN.read_text(encoding="utf-8")
    policy = (MAIN.parent / "ChatPolicy.java").read_text(encoding="utf-8")

    def test_deepseek_page_is_never_opened_while_held(self):
        body = method(self.source, "activeProviders")
        self.assertIn("ChatPolicy.deepSeekHeld(", body)
        self.assertIn("if (PROVIDER_DEEPSEEK.equals(first)) first = PROVIDER_QWEN;", body)
        self.assertIn('if (PROVIDER_DEEPSEEK.equals(second)) second = "";', body)
        self.assertIn("held ? PROVIDER_QWEN : PROVIDER_DEEPSEEK", body)

    def test_deepseek_cannot_be_picked_while_held(self):
        self.assertIn("DeepSeek is off until you turn it back on.", method(self.source, "chooseProvider"))
        self.assertIn("!(held && PROVIDER_DEEPSEEK.equals(provider))", method(self.source, "chooseSecond"))

    def test_hold_lasts_until_the_owner_changes_it(self):
        self.assertIn("DEEPSEEK_RESUME_AT = 4102444800000L;", self.policy)
        bridge = (Path(__file__).resolve().parent / "bridge.py").read_text(encoding="utf-8")
        self.assertRegex(bridge, r"(?m)^DEEPSEEK_RESUME_AT = 4102444800$")

    def test_popup_has_no_paste_reply_until_the_handoff_is_copied(self):
        body = method(self.source, "showQwenHandoff")
        self.assertNotIn('.setNegativeButton("Paste reply"', body)
        self.assertIn("boolean canPaste = copiedJob == job;", body)
        self.assertIn('if (canPaste) dialog.setButton(AlertDialog.BUTTON_NEGATIVE, "Paste reply"', body)
        self.assertIn("copiedJob = job;", method(self.source, "copyHandoff"))

    def test_paste_reply_reads_the_clipboard_only_after_a_copy(self):
        body = method(self.source, "pasteReply")
        self.assertLess(body.index("if (copiedJob != job)"), body.index("getPrimaryClip()"))

    def test_only_paste_reply_reads_the_clipboard(self):
        self.assertEqual(self.source.count("getPrimaryClip()"), 1)
        self.assertIn("getPrimaryClip()", method(self.source, "pasteReply"))


if __name__ == "__main__":
    unittest.main()
