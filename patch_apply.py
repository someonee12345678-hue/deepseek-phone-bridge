#!/usr/bin/env python3
"""Safely validate or apply a chatbot unified diff in a clean Git worktree.

The response is treated only as patch data. This tool never runs code from it.
Default mode validates without changing files. Use --apply to create a new
branch and apply the patch for human review.
"""
from __future__ import annotations

import argparse
import difflib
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


# Edit blocks (9 Dec 2026). DeepSeek's first real job (bridge #73) came back as a diff that
# git rejected ("No valid patches in input"). Chat models copy exact text far more reliably than
# they write unified diffs, so code jobs now ask for find-and-replace blocks:
#   FILE: path/in/FILES
#   <<<<<<< SEARCH
#   exact lines from the file
#   =======
#   replacement lines
#   >>>>>>> REPLACE
# This tool turns them into a normal Git diff against the pinned base, so every later
# check (git apply --check, recovery proof, allowed paths) stays the same.
SEARCH_MARK = "<<<<<<< SEARCH"
DIVIDER_MARK = "======="
REPLACE_MARK = ">>>>>>> REPLACE"
FILE_LINE_RE = re.compile(r"^\s*FILE:\s*`?([^`\s]+)`?\s*$")


def has_edit_blocks(response: str) -> bool:
    return any(line.strip() == SEARCH_MARK for line in response.splitlines())


def parse_edit_blocks(response: str) -> list[tuple[str, str, str]]:
    """Return (path, search, replace) triples, in order. Text outside blocks is ignored."""
    edits: list[tuple[str, str, str]] = []
    current_file = None
    mode = None
    search: list[str] = []
    replace: list[str] = []
    for line in response.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if mode is None:
            match = FILE_LINE_RE.match(line)
            if match:
                current_file = match.group(1)
            elif stripped == SEARCH_MARK:
                if not current_file:
                    raise PatchError("An edit block has no FILE line before it.")
                mode, search, replace = "search", [], []
        elif mode == "search":
            if stripped == DIVIDER_MARK:
                mode = "replace"
            else:
                search.append(line)
        else:
            if stripped == REPLACE_MARK:
                edits.append((current_file, "\n".join(search), "\n".join(replace)))
                mode = None
            else:
                replace.append(line)
    if mode is not None:
        raise PatchError("The last edit block is not closed with >>>>>>> REPLACE.")
    if not edits:
        raise PatchError("No complete edit blocks were found.")
    return edits


def _replace_once(text: str, search: str, replace: str) -> str | None:
    """Exact match first, then a match that ignores trailing spaces on each line."""
    if search in text:
        return text.replace(search, replace, 1)
    lines = text.split("\n")
    wanted = [line.rstrip() for line in search.split("\n")]
    size = len(wanted)
    for start in range(len(lines) - size + 1):
        if [line.rstrip() for line in lines[start:start + size]] == wanted:
            return "\n".join(lines[:start] + replace.split("\n") + lines[start + size:])
    return None


def edits_to_patch(edits: list[tuple[str, str, str]], read_file) -> str:
    """Apply the edits to the base text of each file and return a Git unified diff."""
    originals: dict[str, str | None] = {}
    updated: dict[str, str] = {}
    for number, (path, search, replace) in enumerate(edits, 1):
        if path not in originals:
            originals[path] = read_file(path)
            updated[path] = originals[path] or ""
        if not search.strip():
            if originals[path] is not None or updated[path]:
                raise PatchError(f"Edit {number} ({path}): SEARCH is empty but the file already exists.")
            updated[path] = replace if replace.endswith("\n") else replace + "\n"
            continue
        result = _replace_once(updated[path], search, replace)
        if result is None:
            raise PatchError(f"Edit {number} ({path}): the SEARCH text was not found in the file.")
        updated[path] = result
    parts = []
    for path, before in originals.items():
        after = updated[path]
        if before == after:
            continue
        old_lines = [] if before is None else before.splitlines(keepends=True)
        new_lines = after.splitlines(keepends=True)
        if old_lines and not old_lines[-1].endswith("\n"):
            old_lines[-1] += "\n"
        if new_lines and not new_lines[-1].endswith("\n"):
            new_lines[-1] += "\n"
        header = f"diff --git a/{path} b/{path}\n"
        if before is None:
            header += "new file mode 100644\n"
        body = "".join(difflib.unified_diff(
            old_lines, new_lines,
            fromfile="/dev/null" if before is None else f"a/{path}", tofile=f"b/{path}", n=3))
        parts.append(header + body)
    if not parts:
        raise PatchError("The edit blocks change nothing.")
    return "".join(parts)


def git_file_reader(repo: Path, rev: str):
    def read(path: str) -> str | None:
        shown = subprocess.run(
            ["git", "-C", str(repo), "show", f"{rev}:{path}"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        return shown.stdout if shown.returncode == 0 else None
    return read


def load_patch(response_path: Path, repo: Path | None = None, rev: str = "HEAD") -> tuple[str, int]:
    try:
        response = response_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PatchError(f"Cannot read response file: {exc}") from exc
    if has_edit_blocks(response):
        if repo is None:
            raise PatchError("Edit blocks need the repository to read the base files.")
        edits = parse_edit_blocks(response)
        for path, _search, _replace in edits:
            raw = PurePosixPath(path)
            if raw.is_absolute() or "\\" in path or any(
                    part in ("", ".", "..", ".git") for part in raw.parts):
                raise PatchError(f"Unsafe edit path: {path}")
        patch = edits_to_patch(edits, git_file_reader(repo, rev))
    else:
        patch = extract_patch(response)
    if len(patch.encode("utf-8")) > MAX_PATCH_BYTES:
        raise PatchError("Patch exceeds the 1 MB safety limit.")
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
        patch, files = load_patch(args.response.expanduser(), root, base)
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
        # The bridge forwards only "Git diagnostic:" lines; edit-block problems are ours, not Git's.
        if str(exc).startswith(("Edit ", "An edit block", "The last edit block", "No complete edit",
                                "The edit blocks", "Unsafe edit path", "Expected a unified diff")):
            print(f"Git diagnostic: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
