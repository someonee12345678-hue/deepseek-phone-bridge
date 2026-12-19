"""Whole-file replies (17 Dec 2026): Qwen pastes for bridge #147-#149 gave whole files.

Inputs: made-up replies and local git repos only; no network. Outputs: unittest results.
Errors: none expected.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
import patch_apply
from test_edit_blocks import QUEUE, TARGET, make_repo

NEW_FILES = ["code/quote_check.py", "code/test_quote_check.py"]

QWEN_REPLY = """Here are both files.

FILE: code/quote_check.py
```python
def check(text):
    return text.strip()
```

### `code/test_quote_check.py`

```python
from quote_check import check


def test_check():
    assert check(" a ") == "a"
```

Run the tests with `python -m pytest`.
"""


class ParseTests(unittest.TestCase):
    def test_file_lines_and_headings_name_the_blocks(self):
        files = patch_apply.parse_whole_files(QWEN_REPLY, NEW_FILES)
        self.assertEqual(list(files), NEW_FILES)
        self.assertEqual(files["code/quote_check.py"], "def check(text):\n    return text.strip()\n")
        self.assertTrue(files["code/test_quote_check.py"].startswith("from quote_check import check\n"))

    def test_label_and_first_line_comment_name_the_blocks(self):
        reply = ("```python code/quote_check.py\nA = 1\n```\n"
                 "```python\n# code/test_quote_check.py\nB = 2\n```\n")
        files = patch_apply.parse_whole_files(reply, NEW_FILES)
        self.assertEqual(files["code/quote_check.py"], "A = 1\n")
        self.assertEqual(files["code/test_quote_check.py"], "# code/test_quote_check.py\nB = 2\n")

    def test_a_file_name_alone_is_enough_when_only_one_path_has_it(self):
        reply = "**quote_check.py**\n```python\nA = 1\n```\n"
        self.assertEqual(list(patch_apply.parse_whole_files(reply, NEW_FILES)), ["code/quote_check.py"])

    def test_one_file_and_one_block_need_no_name(self):
        reply = "Sure:\n```python\nA = 1\n```\n"
        self.assertEqual(patch_apply.parse_whole_files(reply, ["app.py"]), {"app.py": "A = 1\n"})

    def test_unnamed_blocks_are_left_out(self):
        reply = QWEN_REPLY + "\n```bash\npython -m pytest\n```\n"
        self.assertEqual(list(patch_apply.parse_whole_files(reply, NEW_FILES)), NEW_FILES)

    def test_two_blocks_for_one_file_are_refused(self):
        reply = "FILE: app.py\n```\nA = 1\n```\nFILE: app.py\n```\nA = 2\n```\n"
        with self.assertRaisesRegex(patch_apply.PatchError, "two code blocks for app.py"):
            patch_apply.parse_whole_files(reply, ["app.py", "other.py"])

    def test_an_unclosed_block_is_refused(self):
        with self.assertRaisesRegex(patch_apply.PatchError, "not closed"):
            patch_apply.parse_whole_files("FILE: app.py\n```python\nA = 1\n", ["app.py"])

    def test_formats_are_told_apart(self):
        self.assertEqual(patch_apply.reply_format(QWEN_REPLY, NEW_FILES), "whole files")
        self.assertEqual(patch_apply.reply_format("```diff\ndiff --git a/x b/x\n```\n", NEW_FILES), "diff")
        self.assertEqual(patch_apply.reply_format(
            "FILE: app.py\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n", ["app.py"]), "edit blocks")
        self.assertEqual(patch_apply.reply_format("No code here.", NEW_FILES), "none")


class LoadTests(unittest.TestCase):
    def load(self, text, allowed):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        checkout, base = make_repo(Path(directory.name))
        reply = Path(directory.name) / "reply.txt"
        reply.write_text(text, encoding="utf-8")
        return patch_apply.load_patch(reply, checkout, base, allowed)

    def test_new_files_become_a_diff(self):
        patch_text, count = self.load(QWEN_REPLY, NEW_FILES)
        self.assertEqual(count, 2)
        self.assertIn("new file mode 100644", patch_text)
        self.assertIn("+    return text.strip()", patch_text)

    def test_an_existing_file_is_replaced_whole(self):
        patch_text, count = self.load("FILE: app.py\n```python\ndef greet():\n    return 'hello'\n```\n",
                                      ["app.py"])
        self.assertEqual(count, 1)
        self.assertIn("-print(greet())", patch_text)
        self.assertIn("+    return 'hello'", patch_text)

    def test_a_file_that_skips_its_middle_is_refused(self):
        with self.assertRaisesRegex(patch_apply.PatchError, "leaves part of the file out"):
            self.load("FILE: app.py\n```python\ndef greet():\n    # ... rest unchanged ...\n```\n", ["app.py"])

    def test_without_files_list_the_old_message_stays(self):
        with self.assertRaisesRegex(patch_apply.PatchError, "Expected a unified diff"):
            self.load(QWEN_REPLY, None)

    def test_a_reply_with_no_code_says_what_is_missing(self):
        with self.assertRaisesRegex(patch_apply.PatchError, "no whole file for app.py"):
            self.load("I can't help with that.", ["app.py"])

    def test_the_patch_tool_applies_whole_files_on_a_review_branch(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout, _base = make_repo(Path(directory))
            reply = Path(directory) / "reply.response.txt"
            reply.write_text(QWEN_REPLY, encoding="utf-8")
            done = subprocess.run(
                [bridge.sys.executable, str(Path(patch_apply.__file__)), "--repo", str(checkout),
                 "--response", str(reply), "--apply", "--branch", "deepseek/8", "--files", ",".join(NEW_FILES)],
                text=True, capture_output=True, check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual((checkout / "code/quote_check.py").read_text(encoding="utf-8"),
                             "def check(text):\n    return text.strip()\n")

    def test_the_note_shows_what_the_reply_held(self):
        note = patch_apply.describe_reply(QWEN_REPLY)
        self.assertIn("2 code blocks (python, python)", note)
        self.assertIn("1 FILE: line,", note)
        self.assertIn("0 SEARCH lines", note)
        self.assertNotIn("Here are both files.", note)
        self.assertNotIn("It looks like other copied text", note)

    def test_the_note_never_quotes_copied_text(self):
        note = patch_apply.describe_reply("Home Trust Secured Visa")
        self.assertNotIn("Home Trust", note)
        self.assertIn("23 characters, 0 code blocks", note)
        self.assertIn("other copied text, not a code answer", note)


class QwenJobTests(unittest.TestCase):
    def setUp(self):
        self.now = bridge.DEEPSEEK_RESUME_AT
        self.enterContext(patch.object(bridge.time, "time", side_effect=lambda: self.now))

    def run_issue(self, root, checkout, base, state, state_path, reply_text, provider="Qwen"):
        self.now += 4 * bridge.HANDOFF_INTERVAL_SECONDS
        issue = {"number": 147, "title": f"[{provider}-Code] made-up quote check", "author": {"login": "owner"},
                 "body": f"{bridge.PROTOCOL}\nTARGET: {TARGET}\nFILES: {', '.join(NEW_FILES)}\nPROMPT:\nAdd it."}
        input_dir, output_dir = root / "in", root / "out"
        output_dir.mkdir(exist_ok=True)
        reports = []

        def run_gh(args, check=True):
            if args[0] == "api":
                return "main"
            if args[:2] == ["pr", "view"]:
                return ""
            if args[:2] == ["pr", "create"]:
                return f"https://github.com/{TARGET}/pull/1"
            raise AssertionError(args)

        with patch.object(bridge, "prepare_target", return_value=(checkout, base)), \
             patch.object(bridge, "repo_slug_from_remote", return_value=TARGET), \
             patch.object(bridge, "run_gh", side_effect=run_gh), \
             patch.object(bridge, "report_code_state", side_effect=lambda *a: reports.append((a[2], a[3]))), \
             patch.object(bridge, "comment_code_and_close"):
            bridge.process_issue(issue, QUEUE, "owner", input_dir, output_dir, checkout, state, state_path)
            if reply_text is not None:
                response = output_dir / state["jobs"]["147"]["output"]
                response.write_text(reply_text, encoding="utf-8")
                bridge.process_issue(issue, QUEUE, "owner", input_dir, output_dir, checkout, state, state_path)
        return reports

    def setup_repo(self, directory):
        root = Path(directory)
        checkout, base = make_repo(root)
        return root, checkout, base, {"schema": 1, "jobs": {}}, root / "state.json"

    def test_new_qwen_jobs_ask_for_whole_files_and_apply_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root, checkout, base, state, state_path = self.setup_repo(directory)
            self.run_issue(root, checkout, base, state, state_path, QWEN_REPLY)
            job = state["jobs"]["147"]
            prompt = (root / "in" / job["input"]).read_text(encoding="utf-8")
            self.assertIn("Reply with whole files.", prompt)
            self.assertTrue(job["whole_files"])
            self.assertEqual(job["publish_result"][1], TARGET)

    def test_deepseek_jobs_keep_edit_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            root, checkout, base, state, state_path = self.setup_repo(directory)
            self.run_issue(root, checkout, base, state, state_path, None, provider="DeepSeek")
            job = state["jobs"]["147"]
            self.assertIn("Reply with edit blocks only.", (root / "in" / job["input"]).read_text(encoding="utf-8"))
            self.assertNotIn("whole_files", job)

    def test_a_qwen_request_already_placed_keeps_its_wording(self):
        with tempfile.TemporaryDirectory() as directory:
            root, checkout, base, state, state_path = self.setup_repo(directory)
            state["jobs"]["147"] = {"input": bridge.make_input_name(147)}  # placed by an older bridge
            self.run_issue(root, checkout, base, state, state_path, None)
            self.assertNotIn("whole_files", state["jobs"]["147"])
            self.assertIn("Reply with edit blocks only.",
                          (root / "in" / state["jobs"]["147"]["input"]).read_text(encoding="utf-8"))

    def test_a_reply_that_cannot_apply_shows_what_it_held(self):
        with tempfile.TemporaryDirectory() as directory:
            root, checkout, base, state, state_path = self.setup_repo(directory)
            reports = self.run_issue(root, checkout, base, state, state_path, "I can't help with that.")
            stage, message = reports[-1]
            self.assertEqual(stage, "reasked-1")
            self.assertIn("What the reply held: 23 characters, 0 code blocks", message)
            self.assertNotIn("I can't help with that.", message)  # never quoted on a public page
            self.assertNotIn("What the reply held", state["jobs"]["147"]["reask_note"])
            self.assertIn("each in its own code block", state["jobs"]["147"]["reask_note"])

    def held_job(self, root, checkout, base, state, state_path, held_text, earlier_text=None):
        """A job like #147 on 17 Dec: all tries used, the last reply held."""
        state["jobs"]["147"] = {"input": bridge.make_input_name(147)}  # placed by an older bridge
        self.run_issue(root, checkout, base, state, state_path, None)
        job = state["jobs"]["147"]
        job["reasks"] = bridge.MAX_REASKS
        job["apply_attempt"] = ("Validate or apply the saved patch failed. Saved reply held for recovery."
                                "\n\nExpected a unified diff beginning with 'diff --git'.")
        response = root / "out" / job["output"]
        response.write_text(held_text, encoding="utf-8")
        if earlier_text is not None:
            base_name = bridge.make_input_name(147).removesuffix(".txt")
            (root / "out" / f"{base_name}_0badc0de.rejected1.txt").write_text(earlier_text, encoding="utf-8")
        return job

    def test_a_held_whole_file_reply_is_applied_once_without_a_new_paste(self):
        with tempfile.TemporaryDirectory() as directory:
            root, checkout, base, state, state_path = self.setup_repo(directory)
            self.held_job(root, checkout, base, state, state_path, QWEN_REPLY)
            reports = self.run_issue(root, checkout, base, state, state_path, None)
            stages = [stage for stage, _message in reports]
            self.assertIn("retry-saved", stages)
            self.assertEqual(state["jobs"]["147"]["publish_result"][1], TARGET)
            self.assertIn("deepseek/147", bridge.git_output(checkout, "branch", "--list"))

    def test_a_checkout_that_moved_on_goes_back_to_the_pinned_base(self):
        with tempfile.TemporaryDirectory() as directory:
            root, checkout, base, state, state_path = self.setup_repo(directory)
            self.held_job(root, checkout, base, state, state_path, QWEN_REPLY)
            (checkout / "later.txt").write_text("later\n", encoding="utf-8")
            bridge.git_output(checkout, "add", "later.txt")
            bridge.git_output(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                              "commit", "-qm", "Later")
            self.run_issue(root, checkout, base, state, state_path, None)
            self.assertEqual(state["jobs"]["147"]["publish_result"][1], TARGET)
            self.assertEqual(bridge.git_output(checkout, "rev-parse", "deepseek/147~1"), base)

    def test_an_earlier_reply_is_used_when_the_last_one_has_no_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root, checkout, base, state, state_path = self.setup_repo(directory)
            job = self.held_job(root, checkout, base, state, state_path, "Sorry, try again.", QWEN_REPLY)
            reports = self.run_issue(root, checkout, base, state, state_path, None)
            self.assertIn(("retry-saved", "Trying an earlier reply to the same job again: it gives whole "
                                          "files, which the bridge can apply now."), reports)
            self.assertEqual((root / "out" / job["output"]).read_text(encoding="utf-8"), QWEN_REPLY)
            self.assertEqual(state["jobs"]["147"]["publish_result"][1], TARGET)

    def test_a_held_reply_that_still_cannot_apply_is_shown_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root, checkout, base, state, state_path = self.setup_repo(directory)
            self.held_job(root, checkout, base, state, state_path, "Sorry, try again.")
            reports = self.run_issue(root, checkout, base, state, state_path, None)
            stage, message = reports[-1]
            self.assertEqual(stage, "failed")
            self.assertIn("What the reply held: 17 characters", message)
            self.assertTrue(state["jobs"]["147"]["format_retry"])
            again = self.run_issue(root, checkout, base, state, state_path, None)
            self.assertEqual(again[-1], reports[-1])


if __name__ == "__main__":
    unittest.main()
