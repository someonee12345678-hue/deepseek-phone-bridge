#!/usr/bin/env python3
"""Safely validate or apply a chatbot unified diff in a clean Git worktree.

The response is treated only as patch data. This tool never runs code from it.
Default mode validates without changing files. Use --apply to create a new
branch and apply the patch for human review.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

MAX_PATCH_BYTES = 1_000_000
FENCE_RE = re.compile(r"```(?:diff|patch)\s*\n(.*?)\n```", re.DOTALL)
HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
APPLY_OPTIONS = ("--recount", "--whitespace=fix")


class PatchError(Exception):
    pass


def report_git_errors(stderr: str) -> None:
    """Forward recognized Git diagnostics without filenames or patch lines."""
    for line in stderr.splitlines()[:15]:
        match = re.fullmatch(
            r"error: ((?:corrupt patch|patch fragment without header) at line \d+"
            r"|No valid patches in input(?: \(allow with .--allow-empty.\))?)", line
        )
        if match:
            print(f"Git diagnostic: error: {match[1]}", file=sys.stderr)
        elif line.startswith("error: patch failed:"):
            print("Git diagnostic: error: patch failed at the target context", file=sys.stderr)
        elif line.startswith("error: ") and line.endswith(": patch does not apply"):
            print("Git diagnostic: error: patch does not apply", file=sys.stderr)
        elif line.startswith("warning: recount:"):
            print("Git diagnostic: warning: recount could not parse a patch line", file=sys.stderr)


def run_git(repo: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or f"git exited {result.returncode}"
        raise PatchError(detail)
    return result.stdout.strip()


def extract_patch(response: str) -> str:
    blocks = FENCE_RE.findall(response)
    if len(blocks) == 1:
        patch = blocks[0].strip() + "\n"
    elif len(blocks) > 1:
        raise PatchError("Response has more than one diff block; provide exactly one.")
    else:
        patch = response.strip() + "\n"
    # Android WebView may include code-block toolbar text in innerText.
    # Remove only known labels, then require a Git diff header immediately.
    lines = patch.lstrip("\ufeff").splitlines()
    while lines and (not lines[0].strip() or lines[0].strip().casefold() in {"diff", "patch", "copy", "download"}):
        lines.pop(0)
    patch = "\n".join(lines).rstrip("\n") + "\n"
    if not patch.startswith("diff --git "):
        raise PatchError("Expected a unified diff beginning with 'diff --git'.")
    if len(patch.encode("utf-8")) > MAX_PATCH_BYTES:
        raise PatchError("Patch exceeds the 1 MB safety limit.")
    return patch

def validate_paths(patch: str) -> int:
    headers = [line for line in patch.splitlines() if line.startswith("diff --git ")]
    if not headers:
        raise PatchError("No Git diff headers were found.")
    for line in headers:
        match = HEADER_RE.fullmatch(line)
        if not match:
            raise PatchError(f"Unsupported diff header: {line}")
        for raw in match.groups():
            path = PurePosixPath(raw)
            if path.is_absolute() or not raw or "\\" in raw:
                raise PatchError(f"Unsafe patch path: {raw}")
            if any(part in ("", ".", "..", ".git") for part in path.parts):
                raise PatchError(f"Unsafe patch path: {raw}")
    forbidden = (
        "GIT binary patch",
        "Binary files ",
        "new file mode 120000",
        "deleted file mode 120000",
        "old mode 120000",
        "new mode 120000",
        "new file mode 160000",
        "deleted file mode 160000",
        "old mode 160000",
        "new mode 160000",
        "rename from ",
        "rename to ",
        "copy from ",
        "copy to ",
    )
    for marker in forbidden:
        if marker in patch:
            raise PatchError(f"Unsupported patch feature: {marker.strip()}")
    return len(headers)


def load_patch(response_path: Path) -> tuple[str, int]:
    try:
        response = response_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PatchError(f"Cannot read response file: {exc}") from exc
    patch = extract_patch(response)
    return patch, validate_paths(patch)


def prepare_repo(repo_arg: Path) -> tuple[Path, str]:
    repo = repo_arg.expanduser().resolve()
    if not repo.is_dir():
        raise PatchError(f"Repository folder does not exist: {repo}")
    root = Path(run_git(repo, "rev-parse", "--show-toplevel")).resolve()
    if run_git(repo, "rev-parse", "--is-inside-work-tree") != "true":
        raise PatchError("Target is not a Git working tree.")
    if run_git(root, "status", "--porcelain"):
        raise PatchError("Target worktree is not clean. Commit or stash changes first.")
    base = run_git(root, "rev-parse", "HEAD")
    return root, base


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path, help="local Git checkout to patch")
    parser.add_argument("--response", required=True, type=Path, help="DeepSeek/chatbot .response.txt file")
    parser.add_argument("--apply", action="store_true", help="create a branch and apply after validation")
    parser.add_argument("--branch", help="new branch name; required with --apply")
    args = parser.parse_args()

    if args.apply and not args.branch:
        parser.error("--branch is required with --apply")
    if not args.apply and args.branch:
        parser.error("--branch is valid only with --apply")

    try:
        root, base = prepare_repo(args.repo)
        patch, files = load_patch(args.response.expanduser())
        check = subprocess.run(
            ["git", "-C", str(root), "apply", "--check", *APPLY_OPTIONS, "-"],
            input=patch,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if check.returncode:
            report_git_errors(check.stderr)
            raise PatchError("git apply --check rejected this patch.")
        print(f"VALID: patch touches {files} file(s); worktree is clean.")
        if not args.apply:
            print("No files changed. Re-run with --apply --branch codex/<name> to create a review branch.")
            return 0

        branch_check = subprocess.run(
            ["git", "-C", str(root), "check-ref-format", "--branch", args.branch],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if branch_check.returncode or not (
            args.branch.startswith("codex/") or re.fullmatch(r"deepseek/[1-9][0-9]*", args.branch)
        ):
            raise PatchError("Branch must start with codex/ or be deepseek/<issue-number>.")
        exists = subprocess.run(
            ["git", "-C", str(root), "show-ref", "--verify", "--quiet", f"refs/heads/{args.branch}"],
            check=False,
        )
        if exists.returncode == 0:
            raise PatchError(f"Branch already exists: {args.branch}")

        run_git(root, "switch", "-c", args.branch, base)
        applied = subprocess.run(
            ["git", "-C", str(root), "apply", *APPLY_OPTIONS, "-"],
            input=patch,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if applied.returncode:
            report_git_errors(applied.stderr)
            raise PatchError("Patch failed to apply.")
        whitespace = subprocess.run(
            ["git", "-C", str(root), "diff", "--check"], capture_output=True, check=False,
        )
        if whitespace.returncode:
            print("Warning: git diff --check reported a problem.", file=sys.stderr)
        changed = run_git(root, "status", "--short")
        print(f"APPLIED on branch {args.branch}. Review these changes:")
        print(changed or "(no tracked changes)")
        print(f"Base commit: {base}")
        print("No code was executed, committed, pushed, or merged.")
        return 0
    except PatchError as exc:
        print(f"Patch stopped safely: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
