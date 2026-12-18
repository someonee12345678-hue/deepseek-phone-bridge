import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import apk_job
import bridge


HEAD = "a" * 40


class ApkJobTests(unittest.TestCase):
    def test_pinned_build_publishes_verified_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            commands = []

            def step(args, cwd, log, **kwargs):
                commands.append(args)
                if args[0] == "bash":
                    apk = cwd / apk_job.APK_PATH
                    apk.parent.mkdir(parents=True)
                    apk.write_bytes(b"fixture APK")

            with patch.object(apk_job, "checkout_head", return_value=HEAD), \
                 patch.object(apk_job, "run_step", side_effect=step):
                result = apk_job.build_apk(root, HEAD, 9, root, root)
            self.assertEqual(commands[1][-1], HEAD)
            self.assertEqual(commands[2], ["bash", "phone-agent/build-on-termux.sh"])
            self.assertEqual(commands[3][:2], ["apksigner", "verify"])
            self.assertIn("SHA-256:", result)
            self.assertEqual((root / f"ChatbotFolderAgent-{HEAD[:10]}-issue-9.apk").read_bytes(), b"fixture APK")

    def test_only_owner_exact_body_and_opt_in_can_build_and_retries_do_not_rebuild(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"schema": 1, "jobs": {}}
            issue = {"number": 9, "body": apk_job.build_body(HEAD), "author": {"login": "owner"}}
            with patch.object(apk_job, "checkout_head", return_value=HEAD), \
                 patch.object(bridge, "run_gh"), \
                 patch.object(bridge, "factory_verdict", return_value="success"), \
                 patch.object(bridge, "report_code_state"), \
                 patch.object(bridge, "build_apk", return_value="fixture result") as build:
                for bad, revision in (({**issue, "author": {"login": "stranger"}}, HEAD),
                                      ({**issue, "body": "arbitrary"}, HEAD), (issue, None)):
                    bridge.process_apk_issue(bad, "example/queue", "owner", state,
                                             root / "state.json", root, revision)
                build.assert_not_called()
                for _ in range(2):
                    bridge.process_apk_issue(issue, "example/queue", "owner", state,
                                             root / "state.json", root, HEAD)
                build.assert_called_once()
                self.assertEqual(state["jobs"]["9"]["status"], "complete")

    def test_old_request_text_is_refused_so_old_workers_never_build(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"schema": 1, "jobs": {}}
            issue = {"number": 9, "body": "PHONE-BRIDGE-BUILD-APK/1", "author": {"login": "owner"}}
            with patch.object(bridge, "report_code_state") as report, \
                 patch.object(bridge, "build_apk") as build:
                bridge.process_apk_issue(issue, "example/queue", "owner", state,
                                         root / "state.json", root, HEAD)
            build.assert_not_called()
            self.assertEqual(report.call_args[0][2], "apk-invalid")
            self.assertEqual(state["jobs"], {})

    def test_request_for_another_commit_is_left_for_the_right_worker(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"schema": 1, "jobs": {}}
            issue = {"number": 9, "body": apk_job.build_body("c" * 40), "author": {"login": "owner"}}
            with patch.object(apk_job, "checkout_head", return_value=HEAD), \
                 patch.object(bridge, "report_code_state") as report, \
                 patch.object(bridge, "build_apk") as build:
                bridge.process_apk_issue(issue, "example/queue", "owner", state,
                                         root / "state.json", root, HEAD)
            build.assert_not_called()
            self.assertEqual(report.call_args[0][2], "apk-wrong-commit")
            self.assertIn("cccccccccc", report.call_args[0][3])
            self.assertEqual(state["jobs"], {})

    def test_build_body_round_trip_and_rejects_short_commits(self):
        self.assertEqual(apk_job.requested_commit(apk_job.build_body(HEAD)), HEAD)
        self.assertEqual(apk_job.requested_commit("  " + apk_job.build_body(HEAD) + "\n"), HEAD)
        self.assertIsNone(apk_job.requested_commit("PHONE-BRIDGE-BUILD-APK/2 commit=abc1234"))
        self.assertIsNone(apk_job.requested_commit(apk_job.build_body(HEAD) + " extra"))
        with self.assertRaises(ValueError):
            apk_job.build_body("abc1234")

    def test_a_trailing_footer_does_not_hide_the_request(self):
        """Some clients staple a footer to an issue body. The request still reads.

        The request itself must still be the whole first line: a commit with
        anything appended to that line, or a second request lower down, is
        refused rather than guessed at.
        """
        footer = "\n\n---\n_Generated by a client that adds this line_\n"
        self.assertEqual(apk_job.requested_commit(apk_job.build_body(HEAD) + footer), HEAD)
        self.assertEqual(
            apk_job.requested_commit(apk_job.build_body(HEAD) + "\n\nNotes for a human.\n"), HEAD
        )
        # Still refused: junk on the request line itself.
        self.assertIsNone(apk_job.requested_commit(apk_job.build_body(HEAD) + " extra" + footer))
        # Still refused: the request is not the first line.
        self.assertIsNone(apk_job.requested_commit("Please build this.\n" + apk_job.build_body(HEAD)))
        # Still refused: two requests in one issue are ambiguous.
        self.assertIsNone(
            apk_job.requested_commit(apk_job.build_body(HEAD) + "\n" + apk_job.build_body("b" * 40))
        )

    def test_checkout_moves_during_build_preparation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(apk_job, "checkout_head", side_effect=[HEAD, "b" * 40]), \
                 patch.object(apk_job, "run_step") as step:
                with self.assertRaises(apk_job.StaleWorkerError):
                    apk_job.build_apk(root, HEAD, 9, root, root)
            self.assertEqual([call.args[0][0] for call in step.call_args_list], ["git", "git"])
            self.assertFalse((root / "apk-build-9.log").exists())

    def test_interrupted_job_is_held(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = {"schema": 1, "jobs": {"9": {"kind": "apk", "status": "running"}}}
            issue = {"number": 9, "body": apk_job.build_body(HEAD), "author": {"login": "owner"}}
            with patch.object(bridge, "report_code_state"), patch.object(bridge, "build_apk") as build:
                bridge.process_apk_issue(issue, "example/queue", "owner", state,
                                         root / "state.json", root, HEAD)
                build.assert_not_called()
            self.assertEqual(state["jobs"]["9"]["status"], "interrupted")

    def test_factory_verdict_reads_only_the_factory_status(self):
        statuses = [{"context": "PR tests", "state": "success"},
                    {"context": "Factory", "state": "failure"}]
        self.assertEqual(apk_job.factory_state(statuses), "failure")
        self.assertEqual(apk_job.factory_state([{"context": "PR tests", "state": "success"}]), "missing")
        self.assertEqual(apk_job.factory_state(None), "missing")
        self.assertEqual(apk_job.factory_state([{"context": "Factory", "state": "odd"}]), "missing")
        with patch.object(bridge, "run_gh", return_value='{"statuses": [{"context": "Factory", "state": "success"}]}') as gh:
            self.assertEqual(bridge.factory_verdict(HEAD), "success")
        self.assertIn(f"repos/{apk_job.BRIDGE_REPO}/commits/{HEAD}/status", gh.call_args[0][0])
        with patch.object(bridge, "run_gh", side_effect=bridge.BridgeError("offline")):
            self.assertEqual(bridge.factory_verdict(HEAD), "missing")
        with patch.object(bridge, "run_gh", return_value="not json"):
            self.assertEqual(bridge.factory_verdict(HEAD), "missing")

    def test_phone_builds_only_commits_the_factory_built_green(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            issue = {"number": 9, "body": apk_job.build_body(HEAD), "author": {"login": "owner"}}
            for verdict in ("pending", "missing", "failure", "error"):
                state = {"schema": 1, "jobs": {}}
                with patch.object(apk_job, "checkout_head", return_value=HEAD), \
                     patch.object(bridge, "factory_verdict", return_value=verdict), \
                     patch.object(bridge, "report_code_state") as report, \
                     patch.object(bridge, "build_apk") as build:
                    bridge.process_apk_issue(issue, "example/queue", "owner", state,
                                             root / "state.json", root, HEAD)
                build.assert_not_called()
                self.assertEqual(report.call_args[0][2], f"apk-factory-{verdict}")
                self.assertIn(HEAD[:10], report.call_args[0][3])
                self.assertEqual(state["jobs"], {}, "a held request is checked again next poll")


if __name__ == "__main__":
    unittest.main()
