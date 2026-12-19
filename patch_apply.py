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


# Whole files (17 Dec 2026). Micah's three Qwen pastes for legal jobs 538-540 (bridge #147-#149)
# came back with no edit blocks and no diff, so nothing was applied. Chat models often answer a
# code job with each whole file in its own code block, under a line that names the file:
#   FILE: code/new_module.py
#   ```python
#   ...the complete file...
#   ```
# Only paths from the job's FILES list are taken. The file's name may also be in the code block's
# label, in a comment on its first line, or in a heading just above it. With one listed file and
# one code block, that block is the file. A whole file replaces the file, so the usual
# git apply --check, allowed paths and review steps all stay the same.
FENCE_OPEN_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
COMMENT_START_RE = re.compile(r"^\s*(#|//|--|/\*|<!--|;|%|\*)")
WHOLE_FILE_LOOKBACK = 3
# A whole file replaces the file, so a block that skips part of it ("# ... rest unchanged ...")
# would delete code. Such a block is refused for a file that already exists.
PLACEHOLDER_RE = re.compile(
    r"^\s*(?:#|//|/\*|<!--|--|;)?\s*(?:\.\.\.|…)\s*(?:\(?\s*)(?:rest|remaining|existing|other|unchanged|same)\b"
    r"|(?:rest|remainder) of (?:the )?(?:file|code|module|class)\b.*\b(?:unchanged|as before|same|omitted)",
    re.IGNORECASE)


def fenced_blocks(response: str) -> list[tuple[int, str, str]]:
    """Find the code blocks in a reply.

    Inputs: the reply text. Outputs: (line number of the opening fence, label, content) for each
    block, in order. Errors: PatchError when a code block is never closed.
    """
    lines = response.replace("\r\n", "\n").split("\n")
    blocks: list[tuple[int, str, str]] = []
    index = 0
    while index < len(lines):
        opening = FENCE_OPEN_RE.match(lines[index])
        if not opening:
            index += 1
            continue
        indent, fence, label = opening.group(1), opening.group(2), opening.group(3).strip()
        closing = re.compile(r"^[ \t]*" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*$")
        body: list[str] = []
        end = index + 1
        while end < len(lines) and not closing.match(lines[end]):
            line = lines[end]
            body.append(line[len(indent):] if indent and line.startswith(indent) else line)
            end += 1
        if end >= len(lines):
            raise PatchError("Whole file: a code block in the reply is not closed.")
        blocks.append((index, label, "\n".join(body)))
        index = end + 1
    return blocks


def _named_path(text: str, allowed: list[str]) -> str | None:
    """Return the one listed path that a line names, by full path or by a file name only it has."""
    found = [path for path in allowed if path in text]
    if len(found) == 1:
        return found[0]
    if found:
        longest = max(found, key=len)
        if all(path in longest for path in found):
            return longest
        return None
    names = {}
    for path in allowed:
        names.setdefault(PurePosixPath(path).name, []).append(path)
    hits = [paths[0] for name, paths in names.items()
            if len(paths) == 1 and re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(name) + r"(?![A-Za-z0-9_-])", text)]
    return hits[0] if len(hits) == 1 else None


def looks_like_diff(response: str) -> bool:
    """True when the reply is a unified diff, bare or in a code block."""
    if response.lstrip("\ufeff \t\r\n").startswith("diff --git "):
        return True
    try:
        blocks = fenced_blocks(response)
    except PatchError:
        return False
    return any(content.lstrip().startswith("diff --git ") for _start, _label, content in blocks)


def parse_whole_files(response: str, allowed: list[str]) -> dict[str, str]:
    """Return {path: complete new content} for the whole files in a reply.

    Inputs: the reply text and the job's FILES list. Outputs: one entry per listed file the reply
    gives in full; empty when it gives none. Errors: PatchError for an unclosed code block, two
    code blocks for the same file, or an empty file.
    """
    blocks = fenced_blocks(response)
    lines = response.replace("\r\n", "\n").split("\n")
    files: dict[str, str] = {}
    previous_end = -1
    for start, label, content in blocks:
        path = _named_path(label, allowed)
        if path is None:
            first = next((line for line in content.split("\n") if line.strip()), "")
            if COMMENT_START_RE.match(first):
                path = _named_path(first, allowed)
        if path is None:
            seen = 0
            for back in range(start - 1, previous_end, -1):
                if not lines[back].strip():
                    continue
                path = _named_path(lines[back], allowed)
                seen += 1
                if path is not None or seen >= WHOLE_FILE_LOOKBACK:
                    break
        previous_end = start + content.count("\n") + 2
        if path is None and len(allowed) == 1 and len(blocks) == 1:
            path = allowed[0]
        if path is None:
            continue
        if path in files:
            raise PatchError(f"Whole file: the reply has two code blocks for {path}; give each file once.")
        if not content.strip():
            raise PatchError(f"Whole file: the code block for {path} is empty.")
        files[path] = content if content.endswith("\n") else content + "\n"
    return files


def files_to_patch(files: dict[str, str], read_file) -> str:
    """Turn {path: complete new content} into a Git unified diff against the base files."""
    parts = []
    for path, after in files.items():
        before = read_file(path)
        if before == after:
            continue
        if before is not None and any(PLACEHOLDER_RE.search(line) for line in after.split("\n")):
            raise PatchError(f"Whole file: the code block for {path} leaves part of the file out "
                             "(a line says the rest is unchanged). Give the complete file, or use edit blocks.")
        old_lines = [] if before is None else before.splitlines(keepends=True)
        new_lines = after.splitlines(keepends=True)
        if old_lines and not old_lines[-1].endswith("\n"):
            old_lines[-1] += "\n"
        header = f"diff --git a/{path} b/{path}\n"
        if before is None:
            header += "new file mode 100644\n"
        body = "".join(difflib.unified_diff(
            old_lines, new_lines,
            fromfile="/dev/null" if before is None else f"a/{path}", tofile=f"b/{path}", n=3))
        parts.append(header + body)
    if not parts:
        raise PatchError("Whole file: the files in the reply are the same as the current files.")
    return "".join(parts)


def reply_format(response: str, allowed: list[str] | None = None) -> str:
    """Name the reply's format: "edit blocks", "diff", "whole files" or "none"."""
    if has_edit_blocks(response):
        return "edit blocks"
    if looks_like_diff(response):
        return "diff"
    if allowed:
        try:
            if parse_whole_files(response, allowed):
                return "whole files"
        except PatchError:
            return "whole files"
    return "none"


def describe_reply(response: str, max_lines: int = 15, max_chars: int = 1200) -> str:
    """Say what a reply that could not be applied held, so a person can see it on the issue.

    Inputs: the reply text. Outputs: a short note: size, code blocks and their labels, FILE: and
    SEARCH lines. Errors: none. The note never quotes the reply: issues are public, and a paste can be
    whatever was on the phone's clipboard (19 Dec 2026: a card name was posted on #176).
    max_lines and max_chars are kept for callers and no longer used.
    """
    text = response.replace("\r\n", "\n")
    try:
        blocks = fenced_blocks(text)
        block_note = f"{len(blocks)} code block{'s' if len(blocks) != 1 else ''}"
        labels = [label for _start, label, _content in blocks if label]
        if labels:
            block_note += " (" + ", ".join(labels[:6]) + ")"
    except PatchError as exc:
        block_note = str(exc).removeprefix("Whole file: ")
    file_lines = sum(1 for line in text.split("\n") if FILE_LINE_RE.match(line))
    search_lines = sum(1 for line in text.split("\n") if line.strip() == SEARCH_MARK)
    diff = looks_like_diff(text)
    plain = not (file_lines or search_lines or diff or "```" in text or "~~~" in text)
    return (f"What the reply held: {len(text):,} characters, {block_note}, {file_lines} FILE: "
            f"line{'s' if file_lines != 1 else ''}, {search_lines} SEARCH line{'s' if search_lines != 1 else ''}"
            f"{', a diff' if diff else ''}."
            + (" It looks like other copied text, not a code answer, so it isn't shown here." if plain else ""))


def git_file_reader(repo: Path, rev: str):
    def read(path: str) -> str | None:
        shown = subprocess.run(
            ["git", "-C", str(repo), "show", f"{rev}:{path}"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        return shown.stdout if shown.returncode == 0 else None
    return read


def load_patch(response_path: Path, repo: Path | None = None, rev: str = "HEAD",
               allowed: list[str] | None = None) -> tuple[str, int]:
    try:
        response = response_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PatchError(f"Cannot read response file: {exc}") from exc
    if not has_edit_blocks(response) and allowed and not looks_like_diff(response):
        files = parse_whole_files(response, allowed)
        if not files:
            raise PatchError("Whole file: the reply has no edit blocks, no diff and no whole file for "
                             + ", ".join(allowed) + ". Put each file under its own FILE: line, "
                             "in one code block.")
        if repo is None:
            raise PatchError("Whole file: whole files need the repository to read the base files.")
        patch = files_to_patch(files, git_file_reader(repo, rev))
    elif has_edit_blocks(response):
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
    parser.add_argument("--files", help="comma-separated FILES list; lets a reply give whole files")
    args = parser.parse_args()
    allowed = [path.strip() for path in args.files.split(",") if path.strip()] if args.files else None

    if args.apply and not args.branch:
        parser.error("--branch is required with --apply")
    if not args.apply and args.branch:
        parser.error("--branch is valid only with --apply")

    try:
        root, base = prepare_repo(args.repo)
        patch, files = load_patch(args.response.expanduser(), root, base, allowed)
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
                                "The edit blocks", "Unsafe edit path", "Expected a unified diff",
                                "Whole file")):
            print(f"Git diagnostic: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
