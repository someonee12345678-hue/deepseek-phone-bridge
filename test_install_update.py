"""In-app update staging (6 Dec 2026): the build drops the APK plus a note into the shared folder."""

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge


class StageUpdateTests(unittest.TestCase):
    def test_gradle_version_reads_code_and_name(self):
        gradle = "android {\n  defaultConfig {\n    versionCode 19\n    versionName '0.5.2'\n  }\n}\n"
        done = subprocess.CompletedProcess([], 0, stdout=gradle, stderr="")
        with patch.object(bridge.subprocess, "run", return_value=done):
            self.assertEqual(bridge.gradle_version(Path("/x"), "abc"), (19, "0.5.2"))

    def test_stage_update_copies_apk_writes_note_and_removes_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "shared"
            folder.mkdir()
            apk = Path(tmp) / "built.apk"
            apk.write_bytes(b"fake-apk-bytes")
            (folder / "folder-agent-update-old0000000-5.apk").write_bytes(b"old")
            (folder / "gh-issue-7.txt").write_text("prompt")
            with patch.object(bridge, "gradle_version", return_value=(19, "0.5.2")):
                line = bridge.stage_update(folder, apk, 62, "0123456789abcdef", Path("/src"))
            self.assertIn("0.5.2 (19)", line)
            target = folder / "folder-agent-update-0123456789-62.apk"
            self.assertEqual(target.read_bytes(), b"fake-apk-bytes")
            self.assertFalse((folder / "folder-agent-update-old0000000-5.apk").exists())
            self.assertTrue((folder / "gh-issue-7.txt").exists())
            note = json.loads((folder / bridge.UPDATE_INFO).read_text())
            self.assertEqual(note["version_code"], 19)
            self.assertEqual(note["file"], target.name)
            self.assertEqual(note["sha256"], hashlib.sha256(b"fake-apk-bytes").hexdigest())
            self.assertFalse(any(p.name.endswith(".txt") and "update" in p.name for p in folder.iterdir()))

    def test_stage_update_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(bridge, "gradle_version", side_effect=ValueError("no version")):
                line = bridge.stage_update(Path(tmp), Path(tmp) / "missing.apk", 1, "abc", Path("/src"))
            self.assertIn("not staged", line)


if __name__ == "__main__":
    unittest.main()
