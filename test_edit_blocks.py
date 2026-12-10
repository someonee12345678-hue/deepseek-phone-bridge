"""Edit blocks and re-asking (9 Dec 2026). Made-up files only; local git repos; no network."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
import patch_apply

TARGET = "someonee12345678-hue/apccs"
QUEUE = "someonee12345678-hue/deepseek-phone-bridge"


def make_repo(root: Path) -> tuple[Path, str]:
    origin = root / "origin.git"
    checkout = root / "checkout"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
    bridge.git_output(checkout, "remote", "add", "origin", str(origin))
    (checkout / "app.py").write_text("def greet():\n    return 'hi'   \n\nprint(greet())\n", encoding="utf-8")
    bridge.git_output(checkout, "add", "app.py")
    bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "Base")
    bridge.git_output(checkout, "push", "-q", "origin", "main")
    return checkout, bridge.git_output(checkout, "rev-parse", "HEAD")


GOOD = """plaintext
Copy
FILE: app.py
<<<<<<< SEARCH
    return 'hi'
=======
    return 'hello'
>>>>>>> REPLACE
FILE: notes/new.md
<<<<<<< SEARCH
=======
A made-up note.
>>>>>>> REPLACE
"""


class EditBlockTests(unittest.TestCase):
    def test_blocks_are_parsed_and_toolbar_text_is_ignored(self):
        edits = patch_apply.parse_edit_blocks(GOOD)
        self.assertEqual([e[0] for e in edits], ["app.py", "notes/new.md"])
        self.assertEqual(edits[0][2], "    return 'hello'")

    def test_search_matches_even_when_trailing_spaces_differ(self):
        # The base line has trailing spaces; the chat page drops them.
        patch_text = patch_apply.edits_to_patch(
            patch_apply.parse_edit_blocks(GOOD),
            lambda path: {"app.py": "def greet():\n    return 'hi'   \n"}.get(path))
        self.assertIn("+    return 'hello'", patch_text)
        self.assertIn("new file mode 100644", patch_text)
        self.assertIn("--- /dev/null", patch_text)

    def test_missing_search_text_is_an_error_naming_the_file(self):
        bad = "FILE: app.py\n<<<<<<< SEARCH\nnot in the file\n=======\nx\n>>>>>>> REPLACE\n"
        with self.assertRaisesRegex(patch_apply.PatchError, "Edit 1 \\(app.py\\): the SEARCH text was not found"):
            patch_apply.edits_to_patch(patch_apply.parse_edit_blocks(bad), lambda p: "other\n")

    def test_an_unclosed_block_is_an_error(self):
        with self.assertRaisesRegex(patch_apply.PatchError, "not closed"):
            patch_apply.parse_edit_blocks("FILE: a.py\n<<<<<<< SEARCH\nx\n=======\ny\n")

    def test_a_block_without_a_file_line_is_an_error(self):
        with self.assertRaisesRegex(patch_apply.PatchError, "no FILE line"):
            patch_apply.parse_edit_blocks("<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n")

    def test_unsafe_paths_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout, base = make_repo(Path(directory))
            reply = Path(directory) / "r.txt"
            reply.write_text("FILE: ../evil.py\n<<<<<<< SEARCH\n=======\nx\n>>>>>>> REPLACE\n", encoding="utf-8")
            with self.assertRaisesRegex(patch_apply.PatchError, "Unsafe edit path"):
                patch_apply.load_patch(reply, checkout, base)

    def test_the_patch_tool_applies_edit_blocks_on_a_review_branch(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout, _base = make_repo(Path(directory))
            reply = Path(directory) / "reply.response.txt"
            reply.write_text(GOOD, encoding="utf-8")
            done = subprocess.run(
                [bridge.sys.executable, str(Path(patch_apply.__file__)), "--repo", str(checkout),
                 "--response", str(reply), "--apply", "--branch", "deepseek/7"],
                text=True, capture_output=True, check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("return 'hello'", (checkout / "app.py").read_text(encoding="utf-8"))
            self.assertEqual((checkout / "notes/new.md").read_text(encoding="utf-8"), "A made-up note.\n")

    def test_a_diff_reply_still_works(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout, base = make_repo(Path(directory))
            reply = Path(directory) / "r.txt"
            reply.write_text("diff --git a/n.txt b/n.txt\nnew file mode 100644\n--- /dev/null\n"
                             "+++ b/n.txt\n@@ -0,0 +1 @@\n+x\n", encoding="utf-8")
            patch_text, files = patch_apply.load_patch(reply, checkout, base)
            self.assertEqual(files, 1)

    def test_code_prompts_ask_for_edit_blocks(self):
        self.assertIn("<<<<<<< SEARCH", bridge.EDIT_BLOCK_INSTRUCTIONS)
        self.assertIn(">>>>>>> REPLACE", bridge.EDIT_BLOCK_INSTRUCTIONS)


class ReaskTests(unittest.TestCase):
    def setUp(self):
        self.now = bridge.DEEPSEEK_RESUME_AT
        self.enterContext(patch.object(bridge.time, "time", side_effect=lambda: self.now))

    def run_issue(self, root, checkout, base, state, state_path, reply_text):
        self.now += bridge.HANDOFF_INTERVAL_SECONDS
        issue = {"number": 73, "title": "[DeepSeek-Code] made-up change", "author": {"login": "owner"},
                 "body": f"{bridge.PROTOCOL}\nTARGET: {TARGET}\nFILES: app.py\nPROMPT:\nChange greet."}
        input_dir, output_dir = root / "in", root / "out"
        output_dir.mkdir(exist_ok=True)
        reports = []

        def run_gh(args, check=True):
            if args[0] == "api":
                return "main"
            if args[:2] == ["pr", "view"]:
                return ""
            if args[:2] == ["pr", "create"]:
                return "https://github.com/someonee12345678-hue/apccs/pull/1"
            raise AssertionError(args)

        with patch.object(bridge, "prepare_target", return_value=(checkout, base)), \
             patch.object(bridge, "repo_slug_from_remote", return_value=TARGET), \
             patch.object(bridge, "run_gh", side_effect=run_gh), \
             patch.object(bridge, "report_code_state", side_effect=lambda *a: reports.append(a[2])), \
             patch.object(bridge, "comment_code_and_close"):
            bridge.process_issue(issue, QUEUE, "owner", input_dir, output_dir, checkout, state, state_path)
            if reply_text is not None:
                response = output_dir / state["jobs"]["73"]["output"]
                response.write_text(reply_text, encoding="utf-8")
                bridge.process_issue(issue, QUEUE, "owner", input_dir, output_dir, checkout, state, state_path)
        return reports

    def test_a_reply_that_cannot_apply_is_sent_back_with_the_reason(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, base = make_repo(root)
            state, state_path = {"schema": 1, "jobs": {}}, root / "state.json"
            bad = "FILE: app.py\n<<<<<<< SEARCH\nnot there\n=======\nx\n>>>>>>> REPLACE\n"
            reports = self.run_issue(root, checkout, base, state, state_path, bad)
            job = state["jobs"]["73"]
            self.assertEqual(job["reasks"], 1)
            self.assertIn("SEARCH text was not found", job["reask_note"])
            self.assertIn("reasked-1", reports)
            self.assertTrue(list((root / "out").glob("*.rejected1.txt")))
            self.assertEqual(bridge.git_output(checkout, "branch", "--show-current"), "main")
            # The next poll writes the request again, with the reason appended.
            self.run_issue(root, checkout, base, state, state_path, None)
            prompt = (root / "in" / job["input"]).read_text(encoding="utf-8")
            self.assertIn("YOUR PREVIOUS REPLY COULD NOT BE APPLIED", prompt)

    def test_after_the_re_ask_limit_the_job_is_held(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, base = make_repo(root)
            state, state_path = {"schema": 1, "jobs": {}}, root / "state.json"
            bad = "FILE: app.py\n<<<<<<< SEARCH\nnot there\n=======\nx\n>>>>>>> REPLACE\n"
            for _ in range(bridge.MAX_REASKS):
                self.run_issue(root, checkout, base, state, state_path, bad)
            reports = self.run_issue(root, checkout, base, state, state_path, bad)
            self.assertEqual(state["jobs"]["73"]["reasks"], bridge.MAX_REASKS)
            self.assertIn("failed", reports)

    def test_an_old_stuck_apply_failure_is_re_asked_not_recovered(self):
        # Bridge #73 on 9 Dec: the apply failed, then every poll said "Recovery held".
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, base = make_repo(root)
            state, state_path = {"schema": 1, "jobs": {}}, root / "state.json"
            self.run_issue(root, checkout, base, state, state_path, None)
            job = state["jobs"]["73"]
            (root / "out" / job["output"]).write_text("diff --git a/app.py b/app.py\nbroken\n", encoding="utf-8")
            job["apply_attempt"] = ("Validate or apply the saved patch failed. Saved reply held for recovery."
                                    "\n\nerror: No valid patches in input")
            reports = self.run_issue(root, checkout, base, state, state_path, None)
            self.assertIn("reasked-1", reports)
            self.assertNotIn("apply_attempt", state["jobs"]["73"])

    def test_an_old_request_is_rewritten_with_the_new_instructions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, base = make_repo(root)
            state, state_path = {"schema": 1, "jobs": {}}, root / "state.json"
            self.run_issue(root, checkout, base, state, state_path, None)
            job = state["jobs"]["73"]
            old = "PHONE-CHAT-PROVIDER: DeepSeek\n\nan older request text"
            (root / "in" / job["input"]).write_text(old + "\n", encoding="utf-8")
            job["prompt_sha256"] = bridge.hashlib.sha256(old.encode("utf-8")).hexdigest()
            self.run_issue(root, checkout, base, state, state_path, None)
            self.assertIn("<<<<<<< SEARCH", (root / "in" / job["input"]).read_text(encoding="utf-8"))

    def test_someone_elses_file_with_the_same_name_is_left_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, base = make_repo(root)
            state, state_path = {"schema": 1, "jobs": {}}, root / "state.json"
            (root / "in").mkdir()
            (root / "in" / bridge.make_input_name(73)).write_text("not ours\n", encoding="utf-8")
            self.run_issue(root, checkout, base, state, state_path, None)
            self.assertEqual((root / "in" / bridge.make_input_name(73)).read_text(encoding="utf-8"), "not ours\n")

    def test_a_good_edit_reply_opens_the_pull_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, base = make_repo(root)
            state, state_path = {"schema": 1, "jobs": {}}, root / "state.json"
            good = "FILE: app.py\n<<<<<<< SEARCH\n    return 'hi'\n=======\n    return 'hello'\n>>>>>>> REPLACE\n"
            self.run_issue(root, checkout, base, state, state_path, good)
            self.assertEqual(state["jobs"]["73"]["publish_result"][1], TARGET)


if __name__ == "__main__":
    unittest.main()
