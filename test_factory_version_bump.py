"""Factory version check (11 Dec 2026): a Java change must raise versionCode.

#132 fixed the Java compile error but kept versionCode 40, so the phone would
not have installed the fix. These tests pin the factory check that now catches it.
"""

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "check_version_bump", Path(__file__).resolve().parent / "factory" / "check_version_bump.py")
check_version_bump = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_version_bump)

GRADLE = "android {{\n  defaultConfig {{\n    versionCode {code}\n    versionName '0.7.{code}'\n  }}\n}}\n"
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
           GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


class VersionBumpCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.write("phone-agent/app/build.gradle", GRADLE.format(code=40))
        self.write("phone-agent/app/src/A.java", "class A {}\n")
        self.commit("start")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, env=ENV)

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def test_java_change_without_bump_fails_with_the_fix(self):
        self.git("switch", "-q", "-c", "fix")
        self.write("phone-agent/app/src/A.java", "class A { int x; }\n")
        self.commit("java only")
        ok, message = check_version_bump.check(self.repo)
        self.assertFalse(ok)
        self.assertIn("raise versionCode to 41", message)

    def test_java_change_with_bump_passes(self):
        self.git("switch", "-q", "-c", "fix")
        self.write("phone-agent/app/src/A.java", "class A { int x; }\n")
        self.write("phone-agent/app/build.gradle", GRADLE.format(code=41))
        self.commit("java and bump")
        self.assertTrue(check_version_bump.check(self.repo)[0])

    def test_uncommitted_and_new_java_counts(self):
        self.write("phone-agent/app/src/B.java", "class B {}\n")
        ok, _ = check_version_bump.check(self.repo)
        self.assertFalse(ok)
        self.write("phone-agent/app/build.gradle", GRADLE.format(code=41))
        self.assertTrue(check_version_bump.check(self.repo)[0])

    def test_push_to_main_checks_the_commit_that_landed(self):
        self.write("phone-agent/app/src/A.java", "class A { int y; }\n")
        self.commit("landed on main")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertFalse(check_version_bump.check(self.repo)[0])

    def test_no_java_change_passes(self):
        self.write("README.md", "docs\n")
        self.commit("docs")
        ok, message = check_version_bump.check(self.repo)
        self.assertTrue(ok)
        self.assertIn("no Java changes", message)


if __name__ == "__main__":
    unittest.main()
