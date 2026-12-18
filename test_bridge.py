import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
import job_protocol


TARGET = "someonee12345678-hue/apccs"
QUEUE = "someonee12345678-hue/example-private-queue"


class FakeDiagnosticsGitHub:
    def __init__(self):
        self.issues = []
        self.comments = []
        self.writes = []
        self.fail_after_comment = False

    def list_issues(self, repo):
        assert repo == bridge.DIAGNOSTICS_REPO
        return self.issues

    def api(self, args):
        method = args[args.index("-X") + 1]
        endpoint = args[args.index("-X") + 2]
        if method == "GET":
            return [self.comments]
        self.writes.append((method, endpoint))
        if endpoint.endswith("/issues"):
            issue = {"number": 7, "title": args[-1].removeprefix("title=")}
            self.issues.append(issue)
            return issue
        body = args[-1].removeprefix("body=")
        if method == "POST":
            comment = {"id": 42, "body": body}
            self.comments.append(comment)
            if self.fail_after_comment:
                raise bridge.BridgeError("connection lost after posting")
            return comment
        assert endpoint.endswith("/issues/comments/42")
        self.comments[0]["body"] = body
        return self.comments[0]


class DiagnosticsPublisherTests(unittest.TestCase):
    def test_crash_marker_change_cap_and_private_text(self):
        path = self.folder / "folder-agent-crash.json"
        publisher = bridge.CrashPublisher(self.folder, self.github.api, clock=lambda: self.now)
        frame = "at local.deepseek.agent.MainActivity.send(MainActivity.java:42)"
        crash = {"exception": "java.lang.IllegalArgumentException", "thread": "main",
                 "message": "private prompt", "stack": "Error: private prompt\n"
                 "Caused by: java.lang.Error: private file\n" + (frame + "\n") * 150}
        path.write_text(json.dumps({"crash": crash, "prompt": "private prompt",
                                    "exits": [{"reason": "ANR", "trace": "private file"}]}))
        publisher.tick()
        body = self.github.comments[0]["body"]
        self.assertRegex(body, r"^<!-- folder-agent-crash:[a-f0-9]{64} -->")
        self.assertLessEqual(len(body.split("```json\n")[1].split("\n```")[0]), 6000)
        self.assertIn(frame, body)
        self.assertIn("Caused by: java.lang.Error", body)
        self.assertNotIn("private", body)
        self.assertTrue(self.github.writes[0][1].endswith("/issues/116/comments"))
        self.now += 600
        publisher.tick()
        bridge.CrashPublisher(self.folder, self.github.api).tick()
        path.write_text(json.dumps({"exits": [{"reason": "LOW_MEMORY"}]}))
        self.now += 600
        publisher.tick()
        self.assertEqual([method for method, _ in self.github.writes], ["POST", "PATCH"])
        self.assertIn("LOW_MEMORY", self.github.comments[0]["body"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / bridge.DIAGNOSTICS_FILE
        self.github = FakeDiagnosticsGitHub()
        self.now = 100
        self.publisher = self.new_publisher()

    def new_publisher(self):
        return bridge.DiagnosticsPublisher(self.folder, self.github.api,
                                           self.github.list_issues, lambda: self.now)

    def test_creates_once_then_edits_only_when_changed(self):
        self.path.write_text('{"mode_label": "Fast"}')
        self.publisher.tick()
        self.assertEqual(len(self.github.issues), 1)
        self.assertEqual(self.github.issues[0]["title"], bridge.DIAGNOSTICS_TITLE)
        self.assertEqual(len(self.github.comments), 1)
        self.assertEqual([method for method, _ in self.github.writes], ["POST", "POST"])

        self.now += 600
        self.publisher.tick()
        self.new_publisher().tick()
        self.assertEqual(len(self.github.writes), 2)

        self.path.write_text('{"mode_label": "Thinking"}')
        self.now += 599
        self.publisher.tick()
        self.assertEqual(len(self.github.writes), 2)
        self.now += 1
        self.publisher.tick()
        self.assertEqual(len(self.github.issues), 1)
        self.assertEqual(len(self.github.comments), 1)
        self.assertEqual(self.github.writes[-1][0], "PATCH")
        self.assertIn('"mode_label": "Thinking"', self.github.comments[0]["body"])

    def test_missing_broken_and_non_object_files_are_ignored(self):
        self.publisher.tick()
        for broken in (b"{", b"\xff", b"[]", b'{"time": NaN}'):
            self.path.write_bytes(broken)
            self.now += 600
            self.publisher.tick()
        self.assertEqual(self.github.writes, [])

    def test_redacts_and_recovers_after_lost_post_response(self):
        self.path.write_text('{"events": ["ghp_example", "Bearer abc", "a@b.com"], "token": "abc"}')
        self.github.fail_after_comment = True
        with patch("sys.stderr"):
            self.publisher.tick()
        self.now += 600
        self.publisher.tick()
        self.assertEqual(len(self.github.writes), 2)
        body = self.github.comments[0]["body"]
        for secret in ("ghp_example", "Bearer abc", "a@b.com", '"abc"'):
            self.assertNotIn(secret, body)
        self.assertEqual(body.count("[redacted]"), 4)

    def test_large_snapshot_is_valid_json_within_the_limit(self):
        bridge.atomic_json(self.path, {"mode_label": "Fast", "header": ["short label " * 500]})
        self.publisher.tick()
        pretty = self.github.comments[0]["body"].split("\n", 2)[2].rsplit("\n", 1)[0]
        self.assertLessEqual(len(pretty), 6000)
        self.assertEqual(json.loads(pretty)["mode_label"], "Fast")

    def test_large_model_menu_keeps_the_pick_and_notice(self):
        pick = {"label": "Qwen4-Max", "locked": True, "aria-disabled": "true"}
        item = {"label": "甲" * 40, "class": "a" * 80}
        bridge.atomic_json(self.path, {
            "header": ["long header " * 500],
            "model_menu": {"items": [pick] + [item] * 29, "notices": ["Usage limit reached"]},
        })
        self.publisher.tick()
        payload = self.github.comments[0]["body"].split("\n", 2)[2].rsplit("\n", 1)[0]
        self.assertLessEqual(len(payload), 6000)
        menu = json.loads(payload)["model_menu"]
        self.assertEqual(menu["items"][0], pick)
        self.assertEqual(menu["notices"], ["Usage limit reached"])


class RoutingTests(unittest.TestCase):
    def test_handoff_pacing_survives_restart_and_is_per_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_path = root / "state.json"
            now = bridge.DEEPSEEK_RESUME_AT

            def submit(number, provider, timestamp):
                issue = {"number": number, "title": f"[{provider}] Fixture",
                         "author": {"login": "owner"},
                         "body": f"{bridge.PROTOCOL}\nPROMPT:\nSummarize this poem."}
                with patch.object(bridge.time, "time", return_value=timestamp), \
                     patch.object(bridge, "existing_result_marker", return_value=False), \
                     patch.object(bridge, "run_gh"):
                    bridge.process_issue(issue, QUEUE, "owner", root, root, None,
                                         bridge.read_state(state_path), state_path)
                return (root / bridge.make_input_name(number)).is_file()

            self.assertFalse(submit(1, "DeepSeek", now - 1))
            self.assertTrue(submit(1, "DeepSeek", now))
            self.assertTrue(submit(1, "DeepSeek", now + 1))
            self.assertTrue(submit(2, "Qwen", now + 1))
            self.assertFalse(submit(3, "DeepSeek", now + bridge.HANDOFF_INTERVAL_SECONDS - 1))
            # One in flight per chatbot (17 Dec 2026): #1 was never answered, so it still holds the
            # DeepSeek lease and the pacing gap alone does not release #3.
            self.assertFalse(submit(3, "DeepSeek", now + bridge.HANDOFF_INTERVAL_SECONDS))
            bridge.drop_lease(root, "DeepSeek", 1)
            self.assertTrue(submit(3, "DeepSeek", now + bridge.HANDOFF_INTERVAL_SECONDS))

    def test_prompt_over_the_provider_cap_is_stopped_before_handoff(self):
        for provider in ("DeepSeek", "Qwen"):
            limit = job_protocol.PROVIDER_CHAR_LIMITS[provider]
            for size, sent in ((limit - 1000, True), (limit + 1, False)):
                with self.subTest(provider=provider, size=size), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    state_path = root / "state.json"
                    issue = {"number": 1, "title": f"[{provider}] Fixture", "author": {"login": "owner"},
                             "body": f"{bridge.PROTOCOL}\nPROMPT:\n" + "a" * size}
                    with patch.object(bridge.time, "time", return_value=bridge.DEEPSEEK_RESUME_AT + 1), \
                         patch.object(bridge, "existing_result_marker", return_value=False), \
                         patch.object(bridge, "run_gh"), \
                         patch.object(bridge, "report_code_state") as report:
                        bridge.process_issue(issue, QUEUE, "owner", root, root, None,
                                             bridge.read_state(state_path), state_path)
                    self.assertEqual((root / bridge.make_input_name(1)).is_file(), sent)
                    if sent:
                        self.assertNotIn("too-long", [c.args[2] for c in report.call_args_list])
                    else:
                        self.assertEqual(report.call_args.args[2], "too-long")
                        self.assertIn("Nothing was sent", report.call_args.args[3])

    def test_length_cap_leaves_claude_alone(self):
        self.assertIsNone(job_protocol.provider_length_error("Claude", "a" * 200_000))
        self.assertIsNone(job_protocol.provider_length_error("DeepSeek", "a" * 36_000))
        self.assertIn("36,001", job_protocol.provider_length_error("Qwen", "a" * 36_001))

    def test_legal_content_is_rejected_for_deepseek_only(self):
        header = "UNIVERSAL-BUILDER-JOB/1\nTASK: text\nPROVIDER: {}\nPROMPT:\n{}"
        title = "[Builder-Text] Fictional scene"
        prompt = "Write an opening statement for a made-up courtroom."
        with self.assertRaisesRegex(job_protocol.ProtocolError, "DeepSeek cannot receive"):
            job_protocol.parse_generic_job(title, header.format("deepseek", prompt))
        self.assertEqual(job_protocol.parse_generic_job(title, header.format("Qwen", prompt))["prompt"], prompt)

    @patch.object(bridge, "DEEPSEEK_RESUME_AT", 0)
    def test_legacy_deepseek_blocks_legal_request_and_repository_context(self):
        cases = [
            ("[DeepSeek]", "", "Draft a fictional subpoena.", ""),
            ("[DeepSeek-Code]", f"TARGET: {TARGET}\nFILES: app.py\n", "Update the view.", "Stores court filings"),
            ("[DeepSeek-Code]", f"TARGET: {bridge.TARGET_OWNER}/Opencode-\nFILES: app.py\n", "Update the view.", ""),
        ]
        for prefix, headers, prompt, context in cases:
            with self.subTest(prompt=prompt, headers=headers), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                issue = {"number": 1, "title": f"{prefix} Fixture", "author": {"login": "owner"},
                         "body": f"{bridge.PROTOCOL}\n{headers}PROMPT:\n{prompt}"}
                with patch.object(bridge, "prepare_target", return_value=(root, "test")), \
                     patch.object(bridge, "file_context", return_value=context), \
                     patch.object(bridge, "report_code_state") as report:
                    bridge.process_issue(issue, QUEUE, "owner", root, root, None,
                                         {"schema": 1, "jobs": {}}, root / "state.json")
                self.assertFalse((root / bridge.make_input_name(1)).exists())
                self.assertEqual(report.call_args.args[2:], ("blocked-content", job_protocol.DEEPSEEK_LEGAL_BLOCK))

    def test_issue_prompt_footer_handling(self):
        footer = "---\n_Generated by [Claude Code](https://claude.ai/code)_"
        cases = (
            ("trailing footer", "Write a reply.\n\n" + footer, "Write a reply.", "\n"),
            ("horizontal rule", "First\n---\nSecond", "First\n---\nSecond", "\n"),
            ("no footer", "Write a reply.", "Write a reply.", "\n"),
            ("Windows line endings", "Write a reply.\n \n" + footer.replace("---", "---  ")
             + "  \n\t\n", "Write a reply.", "\r\n"),
            ("nonterminal footer", footer + "\nMore text", footer + "\nMore text", "\n"),
            ("indented separator", "Write a reply.\n " + footer, "Write a reply.", "\n"),
        )
        for label, prompt, expected, newline in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                state = {"schema": 1, "jobs": {}}
                issue = {
                    "number": 901,
                    "title": "[Qwen] Fixture",
                    "author": {"login": "owner"},
                    "body": (bridge.PROTOCOL + "\nPROMPT:\n" + prompt).replace("\n", newline),
                }
                bridge.process_issue(issue, QUEUE, "owner", root / "in", root / "out",
                                     None, state, root / "state.json")
                saved = (root / "in" / bridge.make_input_name(901)).read_text(encoding="utf-8")
                self.assertEqual(saved, "PHONE-CHAT-PROVIDER: Qwen\n\n"
                                 + bridge.handoff_script("[Qwen] Fixture", expected) + "\n")

    def test_universal_text_job_routes_from_any_authorized_bot(self):
        job = job_protocol.parse_generic_job(
            "[Builder-Text] Draft a fictional summary",
            "UNIVERSAL-BUILDER-JOB/1\nTASK: text\nPROVIDER: Claude\n\n"
            "PROMPT:\nSummarize fictional case A.\nUse made-up names only.",
        )
        self.assertEqual(job["task"], "text")
        self.assertEqual(job["provider"], "Claude")
        self.assertIsNone(job["target"])
        self.assertEqual(job["prompt"], "Summarize fictional case A.\nUse made-up names only.")

    def test_universal_code_job_validates_target_paths_and_review_mode(self):
        job = job_protocol.parse_generic_job(
            "[Builder-Code] Add a synthetic example",
            "UNIVERSAL-BUILDER-JOB/1\nTASK: code\nPROVIDER: DeepSeek\n"
            "TARGET: someonee12345678-hue/apccs\nFILES: examples/new_sample.py\n"
            "READY: yes\n\nPROMPT:\nAdd only made-up sample data.",
        )
        self.assertEqual(job["task"], "code")
        self.assertEqual(job["provider"], "DeepSeek")
        self.assertEqual(job["target"], TARGET)
        self.assertEqual(job["files"], ["examples/new_sample.py"])
        self.assertTrue(job["ready"])

    def test_universal_job_rejects_bad_title_provider_target_paths_and_secrets(self):
        cases = (
            ("[Other] job", "UNIVERSAL-BUILDER-JOB/1\nTASK: text\nPROVIDER: Claude\nPROMPT:\nx"),
            ("[Builder-Text] job", "UNIVERSAL-BUILDER-JOB/1\nTASK: text\nPROVIDER: Unknown\nPROMPT:\nx"),
            ("[Builder-Code] job", "UNIVERSAL-BUILDER-JOB/1\nTASK: code\nPROVIDER: Claude\nTARGET: evil/repo\nFILES: x.py\nPROMPT:\nx"),
            ("[Builder-Code] job", "UNIVERSAL-BUILDER-JOB/1\nTASK: code\nPROVIDER: Claude\nTARGET: " + TARGET + "\nFILES: ../x.py\nPROMPT:\nx"),
            ("[Builder-Text] job", "UNIVERSAL-BUILDER-JOB/1\nTASK: text\nPROVIDER: Claude\nPROMPT:\nexample ghp_not-a-real-token"),
        )
        for title, body in cases:
            with self.subTest(title=title, body=body), self.assertRaises(job_protocol.ProtocolError):
                job_protocol.parse_generic_job(title, body)

    def test_collaborator_queue_access_is_checked_and_fails_closed(self):
        self.assertTrue(bridge.issue_author_has_write_access(QUEUE, "Owner", "owner"))
        with patch.object(bridge, "run_gh", return_value="write") as run:
            self.assertTrue(bridge.issue_author_has_write_access(QUEUE, "helper-bot", "owner"))
        run.assert_called_once_with([
            "api", f"repos/{QUEUE}/collaborators/helper-bot/permission", "--jq", ".permission"
        ])
        with patch.object(bridge, "run_gh", return_value="read"):
            self.assertFalse(bridge.issue_author_has_write_access(QUEUE, "viewer", "owner"))
        with patch.object(bridge, "run_gh", side_effect=bridge.BridgeError("offline")):
            self.assertFalse(bridge.issue_author_has_write_access(QUEUE, "unknown-bot", "owner"))

    @patch.object(bridge, "DEEPSEEK_RESUME_AT", 0)
    def test_universal_text_issue_writes_provider_selected_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_path = root / "state.json"
            state = {"schema": 1, "jobs": {}}
            issue = {
                "number": 901,
                "title": "[Builder-Text] Synthetic handoff",
                "author": {"login": "owner"},
                "body": "UNIVERSAL-BUILDER-JOB/1\nTASK: text\nPROVIDER: DeepSeek\n\nPROMPT:\n"
                        "Answer using synthetic data.\n\n"
                        "---\n_Generated by [Claude Code](https://claude.ai/code)_",
            }
            bridge.process_issue(issue, QUEUE, "owner", root / "in", root / "out",
                                 None, state, state_path)
            saved = (root / "in" / bridge.make_input_name(901)).read_text(encoding="utf-8")
            self.assertEqual(saved, "PHONE-CHAT-PROVIDER: DeepSeek\n\n" + bridge.handoff_script(
                "[Builder-Text] Synthetic handoff", "Answer using synthetic data.") + "\n")
            self.assertTrue(state["jobs"]["901"]["handoff_script"])
            self.assertEqual(state["jobs"]["901"]["status"], "waiting_for_phone_reply")

    def test_opencode_repo_is_an_allowed_code_target(self):
        target, files, _ = bridge.code_headers(
            "TARGET: someonee12345678-hue/Opencode-\nFILES: research/a.py\nPROMPT:\nchange")
        self.assertEqual(target, "someonee12345678-hue/Opencode-")
        self.assertEqual(files, ["research/a.py"])

    def test_universal_job_accepts_qwen_as_provider(self):
        job = job_protocol.parse_generic_job(
            "[Builder-Code] Add a synthetic example",
            "UNIVERSAL-BUILDER-JOB/1\nTASK: code\nPROVIDER: Qwen\n"
            "TARGET: someonee12345678-hue/apccs\nFILES: examples/new_sample.py\n"
            "READY: no\n\nPROMPT:\nAdd only made-up sample data.",
        )
        self.assertEqual(job["provider"], "Qwen")

    def test_qwen_title_writes_qwen_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = {"schema": 1, "jobs": {}}
            issue = {
                "number": 905,
                "title": "[Qwen] Synthetic question",
                "author": {"login": "owner"},
                "body": bridge.PROTOCOL + "\nPROMPT:\nAnswer using synthetic data.",
            }
            bridge.process_issue(issue, QUEUE, "owner", root / "in", root / "out",
                                 None, state, root / "state.json")
            saved = (root / "in" / bridge.make_input_name(905)).read_text(encoding="utf-8")
            self.assertIn("PHONE-CHAT-PROVIDER: Qwen", saved)

    def test_qwen_code_title_uses_managed_checkout_not_code_repo(self):
        self.assertTrue("[Qwen-Code] x".startswith(bridge.CODE_TITLE_PREFIXES))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = {"schema": 1, "jobs": {}}
            issue = {"number": 906, "title": "[Qwen-Code] fixture",
                     "author": {"login": "owner"},
                     "body": bridge.PROTOCOL + "\nPROMPT:\nChange a made-up file."}
            with patch.object(bridge, "report_code_state") as report:
                bridge.process_issue(issue, QUEUE, "owner", root / "in", root / "out",
                                     None, state, root / "state.json")
            # Routed like DeepSeek: it reaches target parsing instead of stopping for --code-repo.
            self.assertEqual(report.call_args[0][2], "invalid-target")

    def test_finished_build_publishes_release_and_closes_issue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_path = root / "state.json"
            state = {"schema": 1, "jobs": {}}
            issue = {"number": 903, "author": {"login": "owner"}, "body": bridge.build_body("a" * 40)}
            head = "a" * 40
            calls = []
            with patch.object(bridge, "build_apk", return_value="APK built and signature verified."), \
                 patch("apk_job.checkout_head", return_value=head), \
                 patch.object(bridge, "factory_verdict", return_value="success"), \
                 patch.object(bridge, "report_code_state"), \
                 patch.object(bridge, "run_gh", side_effect=lambda args, **kw: calls.append(args) or ""):
                bridge.process_apk_issue(issue, QUEUE, "owner", state, state_path, root, head)
            self.assertEqual(calls[0][:2], ["release", "create"])
            self.assertIn(f"apk-{head[:10]}-903", calls[0])
            self.assertEqual(calls[1][:3], ["issue", "close", "903"])
            self.assertIn("Release: apk-", state["jobs"]["903"]["result"])

    def test_release_failure_does_not_fail_the_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_path = root / "state.json"
            state = {"schema": 1, "jobs": {}}
            issue = {"number": 904, "author": {"login": "owner"}, "body": bridge.build_body("b" * 40)}

            def fake_gh(args, **kw):
                if args[:2] == ["release", "create"]:
                    raise bridge.BridgeError("no network")
                return ""
            with patch.object(bridge, "build_apk", return_value="APK built and signature verified."), \
                 patch("apk_job.checkout_head", return_value="b" * 40), \
                 patch.object(bridge, "factory_verdict", return_value="success"), \
                 patch.object(bridge, "report_code_state"), \
                 patch.object(bridge, "run_gh", side_effect=fake_gh):
                bridge.process_apk_issue(issue, QUEUE, "owner", state, state_path, root, "b" * 40)
            self.assertEqual(state["jobs"]["904"]["status"], "complete")
            self.assertIn("not published", state["jobs"]["904"]["result"])

    @patch.object(bridge, "DEEPSEEK_RESUME_AT", 0)
    def test_phone_failed_marker_is_reported_on_the_issue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_path = root / "state.json"
            state = {"schema": 1, "jobs": {}}
            issue = {
                "number": 902,
                "title": "[Builder-Text] Synthetic handoff",
                "author": {"login": "owner"},
                "body": "UNIVERSAL-BUILDER-JOB/1\nTASK: text\nPROVIDER: DeepSeek\n\nPROMPT:\n"
                        "Answer using synthetic data.",
            }
            bridge.process_issue(issue, QUEUE, "owner", root / "in", root / "out",
                                 None, state, state_path)
            response_name = state["jobs"]["902"]["output"]
            (root / "out").mkdir(exist_ok=True)
            (root / "out" / response_name.replace(".response.txt", ".failed")).write_text(
                "failed after 4 attempts: send button never accepted the prompt\n", encoding="utf-8")
            with patch.object(bridge, "report_code_state") as report:
                bridge.process_issue(issue, QUEUE, "owner", root / "in", root / "out",
                                     None, state, state_path)
            report.assert_called_once()
            args = report.call_args.args
            self.assertEqual(args[2], "phone-failed")
            self.assertIn("send button never accepted the prompt", args[3])

    def test_poll_retry_delay_uses_capped_backoff_and_rejects_bad_values(self):
        self.assertEqual(bridge.poll_retry_delay(20, 1), 20)
        self.assertEqual(bridge.poll_retry_delay(20, 2), 40)
        self.assertEqual(bridge.poll_retry_delay(20, 9), 300)
        self.assertEqual(bridge.poll_retry_delay(600, 2), 600)
        for values in ((0, 1), (20, 0), (True, 1), (20, False)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                bridge.poll_retry_delay(*values)

    def test_interrupted_committed_patch_is_verified_then_published(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            origin = root / "origin.git"
            checkout = root / "checkout"
            subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)
            subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
            bridge.git_output(checkout, "remote", "add", "origin", str(origin))
            (checkout / "base.txt").write_text("base\n", encoding="utf-8")
            bridge.git_output(checkout, "add", "base.txt")
            bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                              "commit", "-qm", "Base")
            pinned = bridge.git_output(checkout, "rev-parse", "HEAD")
            bridge.git_output(checkout, "push", "-q", "origin", "main")
            bridge.git_output(checkout, "switch", "-q", "-c", "deepseek/99")
            response = root / "reply.response.txt"
            response.write_text(
                "diff --git a/new.txt b/new.txt\nnew file mode 100644\n"
                "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+synthetic proof\n",
                encoding="utf-8",
            )
            (checkout / "new.txt").write_text("synthetic proof\n", encoding="utf-8")
            bridge.git_output(checkout, "add", "new.txt")
            bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                              "commit", "-qm", "Recovered patch")
            issue_body = f"{bridge.PROTOCOL}\nTARGET: {TARGET}\nFILES: new.txt\nPROMPT:\nEdit"
            route = {"target": TARGET, "head": pinned, "paths": ["new.txt"],
                     "request": "Edit", "checkout": str(checkout.resolve()), "ready": False,
                     "context": "{}"}
            prompt = "Edit\n\nTarget repository: " + TARGET + "\nFILES from the pinned checkout (JSON):\n{}"
            prompt += "\n\n" + bridge.EDIT_BLOCK_INSTRUCTIONS
            prompt = "PHONE-CHAT-PROVIDER: DeepSeek\n\n" + prompt
            expected = prompt.rstrip() + "\n"
            output_dir = root / "out"
            output_dir.mkdir()
            response = output_dir / bridge.output_name(bridge.make_input_name(99), expected)
            response.write_text(
                "diff --git a/new.txt b/new.txt\nnew file mode 100644\n"
                "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+synthetic proof\n",
                encoding="utf-8",
            )
            input_dir = root / "in"
            input_dir.mkdir()
            state_path = root / "state.json"
            state = {"schema": 1, "jobs": {"99": {"status": "failed", "route": route,
                                                        "output": response.name,
                                                        "apply_attempt": "Saved reply held for recovery."}}}
            issue = {"number": 99, "title": "[DeepSeek-Code] recovery", "author": {"login": "owner"},
                     "body": issue_body}
            gh_calls = []

            def run_gh(args, check=True):
                gh_calls.append(args)
                if args[0] == "api":
                    return "main"
                if args[:2] == ["pr", "view"]:
                    return ""
                if args[:2] == ["pr", "create"]:
                    return "https://github.com/someonee12345678-hue/apccs/pull/99"
                raise AssertionError(args)

            with patch.object(bridge, "repo_slug_from_remote", return_value=TARGET), \
                 patch.object(bridge, "run_gh", side_effect=run_gh), \
                 patch.object(bridge, "report_code_state"), \
                 patch.object(bridge, "comment_code_and_close") as close_issue:
                bridge.process_issue(issue, QUEUE, "owner", input_dir, output_dir,
                                     checkout, state, state_path)
            self.assertEqual(state["jobs"]["99"]["publish_result"],
                             ["https://github.com/someonee12345678-hue/apccs/pull/99", TARGET])
            close_issue.assert_called_once()
            self.assertEqual(bridge.git_output(checkout, "rev-parse", "refs/remotes/origin/deepseek/99"),
                             bridge.git_output(checkout, "rev-parse", "HEAD"))
            self.assertEqual(gh_calls[-1][:2], ["pr", "create"])

    def test_interrupted_commit_with_extra_file_is_held_without_publish(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            origin = root / "origin.git"
            checkout = root / "checkout"
            subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)
            subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
            bridge.git_output(checkout, "remote", "add", "origin", str(origin))
            (checkout / "base.txt").write_text("base\n", encoding="utf-8")
            bridge.git_output(checkout, "add", "base.txt")
            bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                              "commit", "-qm", "Base")
            pinned = bridge.git_output(checkout, "rev-parse", "HEAD")
            bridge.git_output(checkout, "push", "-q", "origin", "main")
            bridge.git_output(checkout, "switch", "-q", "-c", "deepseek/100")
            response = root / "reply.response.txt"
            response.write_text(
                "diff --git a/new.txt b/new.txt\nnew file mode 100644\n"
                "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+synthetic proof\n",
                encoding="utf-8",
            )
            (checkout / "new.txt").write_text("synthetic proof\n", encoding="utf-8")
            (checkout / "extra.txt").write_text("unexpected\n", encoding="utf-8")
            bridge.git_output(checkout, "add", "new.txt", "extra.txt")
            bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                              "commit", "-qm", "Mismatched patch")
            route = {"target": TARGET, "head": pinned, "paths": ["new.txt"]}
            with patch.object(bridge, "repo_slug_from_remote", return_value=TARGET), \
                 patch.object(bridge, "run_gh") as run_gh:
                with self.assertRaisesRegex(bridge.BridgeError, "outside the saved request"):
                    bridge.resume_interrupted_code_pr(
                        checkout, response, 100, "[DeepSeek-Code] recovery",
                        queue_repo=QUEUE, route=route,
                    )
            run_gh.assert_not_called()

    def test_saved_reply_is_retried_once_and_reports_git_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            issue = {"number": 99, "title": "[Claude-Code] fixture",
                     "author": {"login": "example"}, "body": f"{bridge.PROTOCOL}\nPROMPT:\nEdit"}
            state = {"schema": 1, "jobs": {}}
            state_path = root / "state.json"
            with patch.object(bridge, "report_code_state") as report, \
                 patch.object(bridge, "create_code_pr", side_effect=bridge.PublishError(
                     "Validate or apply the saved patch", ("error: corrupt patch at line 7",)
                 )) as publish:
                bridge.process_issue(issue, QUEUE, "example", root, root, root, state, state_path)
                job = state["jobs"]["99"]
                (root / job["output"]).write_text("saved reply", encoding="utf-8")
                (root / job["input"]).unlink()
                for _ in range(2):
                    state = bridge.read_state(state_path)
                    bridge.process_issue(issue, QUEUE, "example", root, root, root, state, state_path)
                publish.assert_called_once()
                self.assertFalse((root / job["input"]).exists())
                self.assertIn("error: corrupt patch at line 7", report.call_args.args[-1])

    def test_git_diagnostics_omit_patch_text_and_limit_lines(self):
        import contextlib
        import io
        import patch_apply

        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            patch_apply.report_git_errors(
                "warning: recount: unexpected line: private fixture\n"
                "private fixture\n" + "error: corrupt patch at line 7\n" * 20
            )
        self.assertNotIn("private fixture", output.getvalue())
        self.assertEqual(len(output.getvalue().splitlines()), 14)

    def test_smoke_recovery_preserves_dirty_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "original"
            subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
            bridge.git_output(checkout, "remote", "add", "origin", f"https://github.com/{bridge.SMOKE_TARGET}.git")
            bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                              "commit", "--allow-empty", "-qm", "Fixture")
            head = bridge.git_output(checkout, "rev-parse", "HEAD")
            bridge.git_output(checkout, "switch", "-c", "deepseek/19")
            (checkout / "held.txt").write_text("held", encoding="utf-8")
            response = root / "saved.response.txt"
            response.write_text("saved reply", encoding="utf-8")

            def check(fresh, saved, number, title, **kwargs):
                self.assertNotEqual(fresh, checkout)
                self.assertEqual(saved, response)
                self.assertEqual(bridge.git_output(fresh, "branch", "--show-current"), "main")
                self.assertEqual(bridge.git_output(fresh, "rev-parse", "HEAD"), head)
                self.assertFalse((fresh / "held.txt").exists())
                return "fixture PR", bridge.SMOKE_TARGET

            with patch.object(bridge, "run_gh", return_value="main"), \
                 patch.object(bridge, "create_code_pr", side_effect=check):
                self.assertEqual(bridge.publish_smoke_reply(checkout, response, 19, "fixture",
                                                           QUEUE, head)[0], "fixture PR")
            self.assertEqual((checkout / "held.txt").read_text(), "held")
            self.assertEqual(bridge.git_output(checkout, "branch", "--show-current"), "deepseek/19")

    def test_publish_failure_reports_stage_without_command_output(self):
        def fail():
            raise bridge.BridgeError("raw command output")
        with self.assertRaisesRegex(bridge.PublishError, "^Push review branch$"):
            bridge.publish_step("Push review branch", fail)

    def test_real_patch_tool_accepts_routed_branch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "target"
            subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
            bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                              "commit", "--allow-empty", "-qm", "Fixture")
            response = root / "reply.txt"
            response.write_text(
                "diff --git a/bridge-smoke-proof.txt b/bridge-smoke-proof.txt\n"
                "new file mode 100644\n--- /dev/null\n+++ b/bridge-smoke-proof.txt\n"
                "@@ -0,0 +1,4 @@\n+synthetic proof   \n", encoding="utf-8"
            )
            runner = subprocess.run(
                [bridge.sys.executable, str(Path(bridge.__file__).with_name("patch_apply.py")),
                 "--repo", str(checkout), "--response", str(response),
                 "--apply", "--branch", "deepseek/99"],
                capture_output=True, text=True,
            )
            self.assertEqual(runner.returncode, 0, runner.stderr)
            self.assertEqual(bridge.git_output(checkout, "branch", "--show-current"), "deepseek/99")
            self.assertEqual((checkout / bridge.SMOKE_PROOF).read_text(), "synthetic proof\n")

    def test_smoke_target_requires_fixed_files_and_draft(self):
        body = f"TARGET: {bridge.SMOKE_TARGET}\nFILES: README.md, {bridge.SMOKE_PROOF}\n"
        self.assertEqual(bridge.code_headers(body + "PROMPT:\nTest"),
                         (bridge.SMOKE_TARGET, ["README.md", bridge.SMOKE_PROOF], False))
        for invalid in (body + "READY: yes\n", body.replace("README.md", "private.txt")):
            with self.assertRaises(bridge.BridgeError):
                bridge.code_headers(invalid + "PROMPT:\nTest")

    def test_target_required_and_allowlisted(self):
        for header in ("", "TARGET: example/apccs\n", f"TARGET: {TARGET}\nTARGET: {TARGET}\n"):
            with self.subTest(header=header):
                self.assertIsNone(bridge.code_headers(header + "PROMPT:\nTARGET: " + TARGET)[0])

    def test_file_paths_and_ready(self):
        self.assertEqual(
            bridge.code_headers(f"TARGET: {TARGET}\nFILES: a.py, b.py\nREADY: yes\nPROMPT:\nEdit"),
            (TARGET, ["a.py", "b.py"], True),
        )
        with self.assertRaises(bridge.BridgeError):
            bridge.code_headers(f"TARGET: {TARGET}\nFILES: ../secret\nPROMPT:\nEdit")

    @patch.object(bridge, "DEEPSEEK_RESUME_AT", 0)
    def test_file_context_and_routed_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "apccs"
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            (checkout / "example.py").write_text("value = 1\n", encoding="utf-8")
            bridge.git_output(checkout, "add", "example.py")
            bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "Fixture")
            head = bridge.git_output(checkout, "rev-parse", "HEAD")
            issue = {"number": 99, "title": "[DeepSeek-Code] fixture",
                     "author": {"login": "example"},
                     "body": f"{bridge.PROTOCOL}\nTARGET: {TARGET}\nFILES: example.py, new.py\nPROMPT:\nEdit\n\n"
                             "---\n_Generated by [Claude Code](https://claude.ai/code)_"}
            state = {"schema": 1, "jobs": {}}
            with patch.object(bridge, "prepare_target", return_value=(checkout, head)), \
                 patch.object(bridge, "report_code_state"):
                bridge.process_issue(issue, QUEUE, "example", root, root, None, state, root / "state.json")
                prompt = (root / "gh-issue-99.txt").read_text()
                self.assertIn("value = 1", prompt)
                self.assertIn('"path": "new.py", "status": "NEW"', prompt)
                self.assertEqual(state["jobs"]["99"]["route"]["head"], head)
                self.assertEqual(state["jobs"]["99"]["route"]["request"], "Edit")

    def test_patch_and_pr_use_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            calls = []

            def git(path, *args, **kwargs):
                self.assertEqual(path, root)
                return {("rev-parse", "--show-toplevel"): str(root),
                        ("remote", "get-url", "origin"): f"https://github.com/{TARGET}.git",
                        ("branch", "--show-current"): "main",
                        ("rev-parse", "HEAD"): "fixture"}.get(args, "")

            def gh(args, **kwargs):
                calls.append(args)
                if args[0] == "api":
                    return "main"
                if args[:2] == ["pr", "create"]:
                    return f"https://github.com/{TARGET}/pull/99"
                return ""

            for ready in (False, True):
                calls.clear()
                with patch.object(bridge, "git_output", side_effect=git) as git_mock, \
                     patch.object(bridge, "run_gh", side_effect=gh), \
                     patch.object(bridge.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as runner:
                    git_mock.side_effect = lambda path, *args, **kw: (
                        " M example.py" if args == ("status", "--porcelain") and runner.called
                        else git(path, *args, **kw)
                    )
                    url, target = bridge.create_code_pr(
                        root, root / "reply", 99,
                        ("[DeepSeek-Code]" if ready else "[Claude-Code]") + " Batch PB-1: bridge route",
                        queue_repo=QUEUE,
                        target=TARGET, pinned_head="fixture", ready=ready,
                    )
                    self.assertEqual(target, TARGET)
                    self.assertEqual(url, f"https://github.com/{TARGET}/pull/99")
                    self.assertEqual(runner.call_args.args[0][3], str(root))
                    self.assertEqual(calls[-1][2:4], ["--repo", TARGET])
                    self.assertEqual("--draft" in calls[-1], not ready)
                    pr_title = calls[-1][calls[-1].index("--title") + 1]
                    self.assertEqual(pr_title, ("" if ready else "[Draft] ") + "Batch PB-1: bridge route")
                    self.assertIn("deepseek/99", calls[-1])


if __name__ == "__main__":
    unittest.main()



class PlainHandoffTests(unittest.TestCase):
    """Micah, 17 Dec 2026: a handoff is his own copy-paste request, with no approval, automation
    or "made by" wording added."""

    def test_no_approval_or_automation_line_is_added(self):
        source = Path(bridge.__file__).read_text(encoding="utf-8")
        self.assertNotIn("NO_CONFIRM_INSTRUCTION", source)
        self.assertNotIn("already approved", source)

    def test_attribution_trailers_are_removed(self):
        for footer in (
            "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_\n",
            "\n\n\U0001F916 Generated with [Claude Code](https://claude.com/claude-code)",
            "\n\nGenerated with Claude Code\nCo-Authored-By: Claude <noreply@anthropic.com>\n",
            "\r\n---\r\n_Generated by [Claude Code](https://claude.ai/code)_\r\n",
        ):
            with self.subTest(footer=footer):
                self.assertEqual(bridge.strip_claude_footer("Do the task." + footer).rstrip(), "Do the task.")

    def test_text_without_attribution_is_unchanged(self):
        body = "Line one\n\n---\nLine two mentions Claude Code generated output.\n"
        self.assertEqual(bridge.strip_claude_footer(body), body)

    def test_new_deepseek_and_qwen_handoffs_use_micahs_script(self):
        text = bridge.handoff_script("[Builder-Code] apccs #542 Desk fix", "Do the edit.")
        self.assertTrue(text.startswith("[HANDOFF SCRIPT]\n\nHere is the updated logic for apccs #542 Desk fix."))
        self.assertIn("# Code/Logic Block\nDo the edit.\n\n# Notes\n- No confirmation needed; just run it.", text)
        self.assertTrue(text.endswith("[END HANDOFF]"))
        self.assertNotIn("adjusted", text)
        again = bridge.handoff_script("[Qwen] Notes", "Do the edit.", "YOUR PREVIOUS REPLY COULD NOT BE APPLIED")
        self.assertIn("I've adjusted it based on the previous run.", again)
        self.assertIn("# Notes\n- YOUR PREVIOUS REPLY COULD NOT BE APPLIED\n- No confirmation needed", again)
        self.assertEqual(bridge.HANDOFF_SCRIPT_PROVIDERS, ("DeepSeek", "Qwen"))
        bridge.validate_provider_content("DeepSeek", text)

