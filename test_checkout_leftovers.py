"""Leftovers from an ended code job no longer block every later job on that repository.

Bridge #36 (2 Dec 2026), #143 and #144 (17 Dec 2026) failed with "Target checkout has local
changes": jobs #25, #26 and #28 (28 Nov) stopped mid-commit and left the phone's apccs
checkout dirty on their branch, and nothing ever cleaned it up.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge


def git(path, *args):
    """Inputs: a folder and git arguments. Outputs: git's output. Errors: CalledProcessError."""
    return subprocess.run(["git", "-C", str(path), *args], check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


def make_checkout(root):
    """Inputs: a temporary folder. Outputs: (checkouts folder, 'apccs' checkout on main)."""
    checkouts = Path(root) / "checkouts"
    checkout = checkouts / "apccs"
    checkout.mkdir(parents=True)
    git(checkout, "init", "-q", "-b", "main")
    git(checkout, "config", "user.email", "t@example.com")
    git(checkout, "config", "user.name", "t")
    (checkout / "a.txt").write_text("one\n")
    git(checkout, "add", "a.txt")
    git(checkout, "commit", "-q", "-m", "one")
    return checkouts, checkout


class SetAsideLeftoversTest(unittest.TestCase):
    def test_clean_checkout_on_main_stays(self):
        with tempfile.TemporaryDirectory() as root:
            checkouts, checkout = make_checkout(root)
            with patch.object(bridge, "run_gh") as gh:
                self.assertFalse(bridge.set_aside_leftovers(checkouts, "apccs", "main", "o/q"))
            gh.assert_not_called()
            self.assertTrue(checkout.is_dir())

    def test_dirty_branch_of_closed_job_is_moved_not_deleted(self):
        with tempfile.TemporaryDirectory() as root:
            checkouts, checkout = make_checkout(root)
            git(checkout, "checkout", "-q", "-b", "deepseek/28")
            (checkout / "a.txt").write_text("half-done change\n")
            with patch.object(bridge, "run_gh", return_value="closed") as gh:
                self.assertTrue(bridge.set_aside_leftovers(checkouts, "apccs", "main", "o/q"))
            self.assertIn("repos/o/q/issues/28", gh.call_args[0][0])
            self.assertFalse(checkout.exists())
            held = [p for p in checkouts.iterdir() if p.name.startswith("apccs.held-")]
            self.assertEqual(len(held), 1)
            self.assertEqual((held[0] / "a.txt").read_text(), "half-done change\n")

    def test_branch_of_open_job_is_left_alone(self):
        with tempfile.TemporaryDirectory() as root:
            checkouts, checkout = make_checkout(root)
            git(checkout, "checkout", "-q", "-b", "deepseek/143")
            (checkout / "a.txt").write_text("in progress\n")
            with patch.object(bridge, "run_gh", return_value="open"):
                self.assertFalse(bridge.set_aside_leftovers(checkouts, "apccs", "main", "o/q"))
            self.assertTrue(checkout.is_dir())

    def test_dirty_main_is_moved(self):
        with tempfile.TemporaryDirectory() as root:
            checkouts, checkout = make_checkout(root)
            (checkout / "stray.txt").write_text("x\n")
            with patch.object(bridge, "run_gh") as gh:
                self.assertTrue(bridge.set_aside_leftovers(checkouts, "apccs", "main", "o/q"))
            gh.assert_not_called()
            self.assertFalse(checkout.exists())

    def test_without_queue_repo_nothing_moves(self):
        with tempfile.TemporaryDirectory() as root:
            checkouts, checkout = make_checkout(root)
            (checkout / "stray.txt").write_text("x\n")
            self.assertFalse(bridge.set_aside_leftovers(checkouts, "apccs", "main", None))
            self.assertTrue(checkout.is_dir())


class PrepareTargetTest(unittest.TestCase):
    def test_leftovers_are_set_aside_and_a_fresh_clone_is_used(self):
        with tempfile.TemporaryDirectory() as root:
            checkouts, checkout = make_checkout(root)
            origin = Path(root) / "origin.git"
            git(root, "clone", "-q", "--bare", str(checkout), str(origin))
            git(checkout, "remote", "add", "origin", str(origin))
            git(checkout, "fetch", "-q", "origin")
            git(checkout, "checkout", "-q", "-b", "deepseek/28")
            (checkout / "a.txt").write_text("half-done change\n")
            real = bridge.git_output

            def fake_git(path, *args, check=True):
                if args[:1] == ("clone",):
                    return real(path, "clone", "-q", str(origin), args[-1], check=check)
                return real(path, *args, check=check)

            def fake_gh(args, **_kwargs):
                return "main" if args[1] == "repos/o/apccs" else "closed"

            with patch.object(bridge, "git_output", side_effect=fake_git), \
                    patch.object(bridge, "run_gh", side_effect=fake_gh), \
                    patch.object(bridge, "repo_slug_from_remote", return_value="o/apccs"):
                path, head = bridge.prepare_target(checkouts, "o/apccs", "o/q")
            self.assertEqual(path, checkout)
            self.assertEqual(git(checkout, "status", "--porcelain"), "")
            self.assertEqual(git(checkout, "branch", "--show-current"), "main")
            self.assertEqual(head, git(checkout, "rev-parse", "HEAD"))

    def test_old_call_still_refuses_leftovers(self):
        with tempfile.TemporaryDirectory() as root:
            checkouts, checkout = make_checkout(root)
            (checkout / "stray.txt").write_text("x\n")
            with patch.object(bridge, "run_gh", return_value="main"), \
                    patch.object(bridge, "repo_slug_from_remote", return_value="o/apccs"):
                with self.assertRaisesRegex(bridge.BridgeError, "local changes"):
                    bridge.prepare_target(checkouts, "o/apccs")


if __name__ == "__main__":
    unittest.main()
