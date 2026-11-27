#!/usr/bin/env python3
"""Private GitHub Issues <-> phone chat folder agent bridge for Termux.

The bridge forwards owner-authored issue text to the existing local folder
watcher. It never executes issue content.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


PROTOCOL = "DEEPSEEK-PHONE-BRIDGE/1"
TEXT_TITLE_PREFIXES = ("[DeepSeek]", "[Claude]")
CODE_TITLE_PREFIXES = ("[DeepSeek-Code]", "[Claude-Code]")
MAX_COMMENT_BYTES = 60_000
POLL_SECONDS_DEFAULT = 20


class BridgeError(RuntimeError):
    pass


def run_gh(args: list[str], *, check: bool = True) -> str:
    try:
        proc = subprocess.run(
            ["gh", *args], text=True, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, check=False,
        )
    except FileNotFoundError as exc:
        raise BridgeError("GitHub CLI 'gh' is not installed in Termux.") from exc
    if check and proc.returncode:
        msg = proc.stderr.strip() or f"gh exited with status {proc.returncode}"
        raise BridgeError(msg)
    return proc.stdout.strip()


def gh_json(args: list[str]) -> Any:
    raw = run_gh(args)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BridgeError("GitHub CLI returned invalid JSON.") from exc


def atomic_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def read_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"schema": 1, "jobs": {}}
    except (json.JSONDecodeError, OSError) as exc:
        raise BridgeError(f"Cannot read bridge state file {path}: {exc}") from exc
    if not isinstance(value, dict) or value.get("schema") != 1 or not isinstance(value.get("jobs"), dict):
        raise BridgeError(f"Bridge state file has an unsupported format: {path}")
    return value


def parse_prompt(body: str) -> str | None:
    """Accept only the explicit protocol header followed by PROMPT: text."""
    normalized = body.replace("\r\n", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != PROTOCOL:
        return None
    try:
        marker = lines.index("PROMPT:")
    except ValueError:
        return None
    prompt = "\n".join(lines[marker + 1:]).strip()
    return prompt or None


def make_input_name(issue_number: int) -> str:
    return f"gh-issue-{issue_number}.txt"


def output_name(input_name: str, prompt: str) -> str:
    digest = hashlib.sha256((input_name + "\n" + prompt).encode("utf-8")).hexdigest()[:8]
    base = re.sub(r"(?i)\.txt$", "", input_name)
    return f"{base}_{digest}.response.txt"


def verify_private_repo(repo: str, expected_owner: str) -> str:
    identity = run_gh(["api", "user", "--jq", ".login"])
    if identity.casefold() != expected_owner.casefold():
        raise BridgeError(
            f"gh is signed in as {identity!r}, expected {expected_owner!r}. "
            "No prompts were read or sent."
        )
    visibility = run_gh(["api", f"repos/{repo}", "--jq", ".visibility"])
    if visibility != "private":
        raise BridgeError(
            f"Repository {repo} reports visibility {visibility!r}; this bridge requires a private repo."
        )
    return identity


def list_issues(repo: str) -> list[dict[str, Any]]:
    # gh issue list uses GraphQL; use REST so polling avoids that endpoint.
    pages = gh_json([
        "api", "--paginate", "--slurp", "--method", "GET", f"repos/{repo}/issues",
        "-f", "state=open", "-F", "per_page=100",
    ])
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        raise BridgeError("GitHub REST issue list was not a JSON page array.")
    issues: list[dict[str, Any]] = []
    for page in pages:
        for issue in page:
            # The REST issues endpoint also returns pull requests.
            if not isinstance(issue, dict) or "pull_request" in issue:
                continue
            user = issue.get("user") or {}
            issues.append({
                "number": issue.get("number"),
                "title": issue.get("title"),
                "body": issue.get("body"),
                "author": {"login": user.get("login", "") if isinstance(user, dict) else ""},
            })
    return issues


def existing_result_marker(repo: str, issue_number: int, marker: str) -> bool:
    bodies = run_gh([
        "api", "--paginate", f"repos/{repo}/issues/{issue_number}/comments",
        "--jq", ".[].body",
    ])
    return marker in bodies


def comment_and_close(repo: str, issue_number: int, prompt: str, input_name: str,
                      response_path: Path, state: dict[str, Any], state_path: Path) -> None:
    answer = response_path.read_text(encoding="utf-8", errors="replace").strip()
    if not answer:
        return
    answer_bytes = answer.encode("utf-8")
    if len(answer_bytes) > MAX_COMMENT_BYTES:
        print(f"Issue #{issue_number}: reply is over {MAX_COMMENT_BYTES} bytes; left local for review.")
        return
    digest = hashlib.sha256(answer_bytes).hexdigest()[:16]
    marker = f"<!-- deepseek-phone-bridge-result:{issue_number}:{digest} -->"
    if not existing_result_marker(repo, issue_number, marker):
        comment_body = (
            f"Chatbot reply for request #{issue_number}:\n\n{answer}\n\n{marker}"
        )
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as f:
            f.write(comment_body)
            body_file = Path(f.name)
        try:
            run_gh(["issue", "comment", str(issue_number), "--repo", repo, "--body-file", str(body_file)])
        finally:
            body_file.unlink(missing_ok=True)
    # If a prior pass posted the marker but failed to close, this safely
    # completes the close without posting a duplicate reply.
    run_gh(["api", "-X", "PATCH", f"repos/{repo}/issues/{issue_number}", "-f", "state=closed"], check=False)
    state["jobs"][str(issue_number)] = {
        "status": "complete",
        "input": input_name,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "output": response_path.name,
        "result_sha256": hashlib.sha256(answer_bytes).hexdigest(),
    }
    atomic_json(state_path, state)
    print(f"Issue #{issue_number}: reply posted and job marked complete.")


def git_output(repo_path: Path, *args: str, check: bool = True) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_path), *args],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
    except FileNotFoundError as exc:
        raise BridgeError("Git is not installed in Termux.") from exc
    if check and proc.returncode:
        raise BridgeError(proc.stderr.strip() or proc.stdout.strip() or "Git command failed.")
    return proc.stdout.strip()


def repo_slug_from_remote(repo_path: Path) -> str:
    remote = git_output(repo_path, "remote", "get-url", "origin")
    match = re.search(r"(?:github\.com[:/])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$", remote)
    if not match:
        raise BridgeError("Code target origin must be a GitHub repository URL.")
    return match.group(1)


def create_code_pr(repo_path: Path, response_path: Path, issue_number: int,
                   issue_title: str) -> tuple[str, str]:
    root = Path(git_output(repo_path, "rev-parse", "--show-toplevel")).resolve()
    repo_slug = repo_slug_from_remote(root)
    base = run_gh(["api", f"repos/{repo_slug}", "--jq", ".default_branch"])
    branch = f"codex/issue-{issue_number}"
    existing = run_gh(
        ["pr", "view", branch, "--repo", repo_slug, "--json", "url", "--jq", ".url"],
        check=False,
    )
    if existing.startswith("https://github.com/"):
        return existing, repo_slug

    current = git_output(root, "branch", "--show-current")
    if current != base:
        raise BridgeError(f"Code checkout must be clean and on its default branch ({base}); found {current}.")
    if git_output(root, "status", "--porcelain"):
        raise BridgeError("Code checkout has local changes; commit or stash them before patch mode.")
    remote_branch = git_output(root, "ls-remote", "--heads", "origin", branch)
    if remote_branch:
        raise BridgeError(f"Remote branch {branch} already exists but has no visible pull request.")

    patch_tool = Path(__file__).with_name("patch_apply.py")
    if not patch_tool.is_file():
        raise BridgeError(f"Patch tool is missing: {patch_tool}")
    applied = subprocess.run(
        [sys.executable, str(patch_tool), "--repo", str(root), "--response", str(response_path),
         "--apply", "--branch", branch],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if applied.returncode:
        detail = applied.stderr.strip() or applied.stdout.strip() or "Patch validation/application failed."
        raise BridgeError(detail)

    changed = git_output(root, "status", "--porcelain")
    if not changed:
        raise BridgeError("Patch produced no changes.")
    git_output(root, "add", "--all")
    clean_title = re.sub(r"[^A-Za-z0-9 ._-]", "", issue_title).strip()[:64] or f"issue {issue_number}"
    git_output(root, "commit", "-m", f"Chatbot proposal: {clean_title}")
    git_output(root, "push", "--set-upstream", "origin", branch)

    pr_title = f"[Draft] {clean_title}"[:120]
    pr_body = (
        f"Proposed code patch from phone bridge issue #{issue_number}.\n\n"
        "The patch was applied on an isolated branch after validation. "
        "No chatbot-provided commands were executed and no tests were run. "
        "Review the diff before merging."
    )
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as f:
        f.write(pr_body)
        body_file = Path(f.name)
    try:
        pr_url = run_gh([
            "pr", "create", "--repo", repo_slug, "--draft", "--base", base,
            "--head", branch, "--title", pr_title, "--body-file", str(body_file),
        ])
    finally:
        body_file.unlink(missing_ok=True)
    if not pr_url.startswith("https://github.com/"):
        raise BridgeError("Pull request command returned no GitHub URL.")
    git_output(root, "switch", base)
    return pr_url, repo_slug


def comment_code_and_close(repo: str, issue_number: int, pr_url: str, state: dict[str, Any],
                           state_path: Path, input_name: str) -> None:
    digest = hashlib.sha256(pr_url.encode("utf-8")).hexdigest()[:16]
    marker = f"<!-- deepseek-phone-bridge-code-result:{issue_number}:{digest} -->"
    if not existing_result_marker(repo, issue_number, marker):
        body = (
            f"Validated code patch applied on a separate branch. Draft PR for review: {pr_url}\n\n"
            "No chatbot-provided commands were executed. Tests were not run.\n\n" + marker
        )
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as f:
            f.write(body)
            body_file = Path(f.name)
        try:
            run_gh(["issue", "comment", str(issue_number), "--repo", repo, "--body-file", str(body_file)])
        finally:
            body_file.unlink(missing_ok=True)
    run_gh(["api", "-X", "PATCH", f"repos/{repo}/issues/{issue_number}", "-f", "state=closed"], check=False)
    state["jobs"][str(issue_number)] = {
        "status": "complete",
        "output": pr_url,
        "input": input_name,
    }
    atomic_json(state_path, state)
    print(f"Issue #{issue_number}: draft code PR created and issue marked complete: {pr_url}")


def process_issue(issue: dict[str, Any], repo: str, owner: str, input_dir: Path,
                  output_dir: Path, code_repo: Path | None,
                  state: dict[str, Any], state_path: Path) -> None:
    number = issue.get("number")
    title = issue.get("title") or ""
    author = (issue.get("author") or {}).get("login") or ""
    code_mode = title.startswith(CODE_TITLE_PREFIXES)
    text_mode = title.startswith(TEXT_TITLE_PREFIXES)
    if not isinstance(number, int) or author.casefold() != owner.casefold():
        return
    if not (text_mode or code_mode):
        return
    if code_mode and code_repo is None:
        print(f"Issue #{number}: code mode needs --code-repo; no prompt was dispatched.")
        return
    prompt = parse_prompt(issue.get("body") or "")
    if prompt is None:
        print(f"Issue #{number}: ignored; missing {PROTOCOL} / PROMPT header.")
        return

    key = str(number)
    current = state["jobs"].get(key, {})
    if current.get("status") == "complete":
        return
    input_name = make_input_name(number)
    if code_mode:
        prompt = (
            prompt.rstrip()
            + "\n\nReturn exactly one fenced diff block marked diff, containing a standard Git unified diff. "
            "Do not include prose, shell commands, or anything outside the diff block."
        )
    provider = "Claude" if title.startswith(("[Claude]", "[Claude-Code]")) else "DeepSeek"
    prompt = f"PHONE-CHAT-PROVIDER: {provider}\n\n" + prompt
    expected = prompt.rstrip() + "\n"
    input_path = input_dir / input_name
    response_path = output_dir / output_name(input_name, expected)
    if input_path.exists():
        existing = input_path.read_text(encoding="utf-8", errors="replace")
        if existing != expected:
            print(f"Issue #{number}: local input name conflict; leaving it untouched.")
            return
    else:
        input_dir.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=input_name + ".", dir=input_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(expected)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_name, input_path)
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
        print(f"Issue #{number}: prompt placed in {input_path}.")
    state["jobs"][key] = {
        "status": "waiting_for_phone_reply",
        "input": input_name,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "output": response_path.name,
    }
    atomic_json(state_path, state)
    if not response_path.is_file():
        return
    if code_mode:
        try:
            assert code_repo is not None
            pr_url, target_repo = create_code_pr(code_repo, response_path, number, title)
        except (BridgeError, OSError) as exc:
            print(f"Issue #{number}: code patch held for review: {exc}")
            return
        comment_code_and_close(repo, number, pr_url, state, state_path, input_name)
    else:
        comment_and_close(repo, number, prompt, input_name, response_path, state, state_path)

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="private GitHub repo, owner/name")
    parser.add_argument("--owner", required=True, help="GitHub account allowed to submit jobs")
    parser.add_argument("--input", type=Path, default=Path.home() / "storage/shared/code_requests",
                        help="shared folder for prompts; replies use this folder by default")
    parser.add_argument("--output", type=Path, default=None,
                        help="optional separate reply folder; defaults to --input")
    parser.add_argument("--state", type=Path, default=Path.home() / ".deepseek_phone_bridge_state.json")
    parser.add_argument("--code-repo", type=Path, default=None,
                        help="local clean GitHub checkout used only for [DeepSeek-Code] or [Claude-Code] issues")
    parser.add_argument("--poll", type=int, default=POLL_SECONDS_DEFAULT)
    parser.add_argument("--once", action="store_true", help="perform one poll and exit")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/name")
    if args.poll < 5:
        parser.error("--poll must be at least 5 seconds")
    if args.output is None:
        args.output = args.input
    args.input = args.input.expanduser()
    args.output = args.output.expanduser()
    args.state = args.state.expanduser()
    if args.code_repo is not None:
        args.code_repo = args.code_repo.expanduser()
    repo_owner = args.repo.split("/", 1)[0]
    if repo_owner.casefold() != args.owner.casefold():
        parser.error("--owner must match the owner portion of --repo")

    try:
        identity = verify_private_repo(args.repo, args.owner)
        print(f"Authenticated as {identity}; private repo verified: {args.repo}.")
        print("Chat issues return replies; [DeepSeek-Code] and [Claude-Code] issues apply validated diff data and open draft PRs. No chatbot commands are executed.")
        state = read_state(args.state)
        while True:
            try:
                for issue in sorted(list_issues(args.repo), key=lambda x: x.get("number", 0)):
                    process_issue(issue, args.repo, args.owner, args.input, args.output,
                                  args.code_repo, state, args.state)
            except BridgeError as exc:
                print(f"Poll warning: {exc}", file=sys.stderr)
            if args.once:
                return 0
            time.sleep(args.poll)
    except BridgeError as exc:
        print(f"Bridge stopped: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Bridge stopped by user.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
