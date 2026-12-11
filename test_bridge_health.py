"""Heartbeat for the Folder Agent's red / amber / green bar (5 Dec 2026)."""

import fcntl
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge

HERE = Path(__file__).resolve().parent


class HeartbeatTests(unittest.TestCase):
    def test_public_error_drops_addresses_and_urls(self):
        raw = ('Get "https://api.github.com/repos/o/r/issues?per_page=100&state=open": '
               'read tcp 10.1.2.3:47056->140.82.112.6:443: read: connection timed out')
        text = bridge.public_error(raw)
        self.assertNotIn("10.1.2.3", text)
        self.assertNotIn("140.82.112.6", text)
        self.assertNotIn("https://", text)
        self.assertIn("connection timed out", text)
        self.assertLessEqual(len(bridge.public_error("x" * 500)), 160)

    def test_waiting_jobs_only_lists_open_issues_still_waiting(self):
        state = {"schema": 1, "jobs": {
            "52": {"status": "waiting_for_phone_reply", "input": "gh-issue-52.txt", "placed_at": 100.0},
            "49": {"status": "waiting_for_phone_reply", "input": "gh-issue-49.txt"},
            "25": {"status": "waiting_for_phone_reply", "input": "gh-issue-25.txt"},
            "30": {"status": "complete", "input": "gh-issue-30.txt"},
        }}
        jobs = bridge.waiting_jobs(state, {49, 52, 30})
        self.assertEqual([j["issue"] for j in jobs], [49, 52])
        self.assertEqual(jobs[1], {"issue": 52, "input": "gh-issue-52.txt", "placed_at": 100.0})
        self.assertEqual(jobs[0]["placed_at"], 0)

    def test_write_status_writes_heartbeat_for_the_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            health = {"pid": 1, "started_at": 10.0, "commit": "abc", "poll_seconds": 20,
                      "last_ok_at": 0, "failure_streak": 2, "last_error": "TLS handshake timeout"}
            state = {"schema": 1, "jobs": {"52": {"status": "waiting_for_phone_reply",
                                                  "input": "gh-issue-52.txt", "placed_at": 5.0}}}
            bridge.write_status(folder, health, state, {52}, now=1000.0)
            data = json.loads((folder / bridge.STATUS_FILE).read_text())
            self.assertEqual(data["updated_at"], 1000.0)
            self.assertEqual(data["failure_streak"], 2)
            self.assertEqual(data["jobs"][0]["issue"], 52)
            self.assertEqual(sorted(p.name for p in folder.iterdir()), [bridge.STATUS_FILE])
            self.assertFalse(bridge.STATUS_FILE.endswith(".txt"))

    def test_write_status_never_raises(self):
        with patch.object(bridge, "atomic_json", side_effect=OSError("disk full")):
            bridge.write_status(Path("/nonexistent"), {}, {"jobs": {}}, set(), now=1.0)

    def test_failed_and_recovered_polls_update_the_heartbeat(self):
        calls = {"n": 0}

        def fake_list(_repo):
            calls["n"] += 1
            if calls["n"] == 1:
                raise bridge.BridgeError("TLS handshake timeout")
            return []

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            written = []
            real_write = bridge.write_status

            def capture(folder_arg, health, state, open_numbers, now=None):
                written.append(dict(health))
                real_write(folder_arg, health, state, open_numbers, now)

            argv = ["bridge.py", "--repo", "o/r", "--owner", "o", "--input", str(folder),
                    "--state", str(folder / "state.json"), "--poll", "5"]
            with patch("sys.argv", argv), \
                    patch.object(bridge, "verify_private_repo", return_value="o"), \
                    patch.object(bridge, "list_issues", side_effect=fake_list), \
                    patch.object(bridge, "write_status", side_effect=capture), \
                    patch.object(bridge.time, "sleep", side_effect=[None, KeyboardInterrupt]):
                self.assertEqual(bridge.main(), 130)
            self.assertEqual(written[0]["failure_streak"], 1)
            self.assertIn("TLS handshake timeout", written[0]["last_error"])
            self.assertEqual(written[1]["failure_streak"], 0)
            self.assertGreater(written[1]["last_ok_at"], 0)
            heartbeat = json.loads((folder / bridge.STATUS_FILE).read_text())
            lock = json.loads((folder / "bridge.lock").read_text())
            self.assertEqual(heartbeat["pid"], os.getpid())
            self.assertGreater(heartbeat["started_at"], 0)
            self.assertEqual(lock["pid"], heartbeat["pid"])
            self.assertEqual(lock["started_at"], heartbeat["started_at"])
            self.assertEqual(lock["approved_head"][:10], heartbeat["commit"])


class WorkerLifecycleTests(unittest.TestCase):
    HEAD = "a" * 40
    MOVED = "b" * 40

    def argv(self, folder, *options):
        return ["bridge.py", "--repo", "o/r", "--owner", "o", "--input", str(folder),
                "--state", str(folder / "state.json"), *options]

    def test_second_instance_exits_before_authenticating(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with (folder / "bridge.lock").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                json.dump({"pid": 123}, lock)
                lock.flush()
                with patch("sys.argv", self.argv(folder, "--once")), \
                     patch.object(bridge, "verify_private_repo") as verify, \
                     patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    self.assertEqual(bridge.main(), 3)
                verify.assert_not_called()
                self.assertIn("another worker is running (pid 123)", stderr.getvalue())

    def test_moved_head_refuses_build_and_exits(self):
        issue = {"number": 9, "title": bridge.BUILD_TITLE, "body": bridge.build_body(self.HEAD),
                 "author": {"login": "o"}}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch("sys.argv", self.argv(folder, "--once", "--enable-apk-build")), \
                 patch.object(bridge, "verify_source", return_value=self.HEAD), \
                 patch.object(bridge, "verify_private_repo", return_value="o"), \
                 patch.object(bridge, "list_issues", return_value=[issue]), \
                 patch("apk_job.checkout_head", return_value=self.MOVED), \
                 patch.object(bridge, "build_apk") as build, \
                 patch.object(bridge, "report_code_state") as report:
                self.assertEqual(bridge.main(), 4)
            report.assert_called_once_with(
                "o/r", 9, "apk-stale-worker",
                f"Worker is older than the checkout (running {self.HEAD}, checkout {self.MOVED}); restart the worker",
            )
            build.assert_not_called()
            self.assertFalse((folder / "state.json").exists())
            with (folder / "bridge.lock").open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_backoff_checks_head_after_one_minute(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch("sys.argv", self.argv(folder, "--poll", "120")), \
                 patch.object(bridge, "checkout_head", return_value=self.HEAD), \
                 patch.object(bridge, "verify_private_repo", return_value="o"), \
                 patch.object(bridge, "list_issues", side_effect=bridge.BridgeError("offline")) as poll, \
                 patch("apk_job.checkout_head", return_value=self.MOVED), \
                 patch.object(bridge.time, "monotonic", return_value=10), \
                 patch.object(bridge.time, "sleep") as sleep:
                self.assertEqual(bridge.main(), 4)
            sleep.assert_called_once_with(60)
            poll.assert_called_once()


@unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "needs a JDK")
class AppHealthLogicTests(unittest.TestCase):
    def test_bridge_health_java_checks_pass(self):
        src = HERE / "phone-agent"
        with tempfile.TemporaryDirectory() as out:
            subprocess.run(["javac", "-d", out,
                            str(src / "app/src/main/java/local/deepseek/agent/BridgeHealth.java"),
                            str(src / "test/local/deepseek/agent/BridgeHealthTest.java")],
                           check=True, capture_output=True)
            run = subprocess.run(["java", "-cp", out, "local.deepseek.agent.BridgeHealthTest"],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


    def test_chat_policy_java_checks_pass(self):
        src = HERE / "phone-agent"
        with tempfile.TemporaryDirectory() as out:
            subprocess.run(["javac", "-d", out,
                            str(src / "app/src/main/java/local/deepseek/agent/ChatPolicy.java"),
                            str(src / "test/local/deepseek/agent/ChatPolicyTest.java")],
                           check=True, capture_output=True)
            run = subprocess.run(["java", "-cp", out, "local.deepseek.agent.ChatPolicyTest"],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
