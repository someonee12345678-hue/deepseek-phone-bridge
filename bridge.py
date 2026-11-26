#!/usr/bin/env python3
"""Private GitHub Issues <-> DeepSeek Folder Agent bridge for Termux.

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
TITLE_PREFIX = "[DeepSeek]"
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
    value = gh_json([
        "issue", "list", "--repo", repo, "--state", "open", "--limit", "100",
        "--json", "number,title,body,author",
    ])
    if not isinstance(value, list):
        raise BridgeError("GitHub issue list was not a JSON array.")
    return value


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
            f"DeepSeek reply for request #{issue_number}:\n\n{answer}\n\n{marker}"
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


def process_issue(issue: dict[str, Any], repo: str, owner: str, input_dir: Path,
                  output_dir: Path, state: dict[str, Any], state_path: Path) -> None:
    number = issue.get("number")
    title = issue.get("title") or ""
    author = (issue.get("author") or {}).get("login") or ""
    if not isinstance(number, int) or author.casefold() != owner.casefold():
        return
    if not title.startswith(TITLE_PREFIX):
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
    input_path = input_dir / input_name
    expected = prompt.rstrip() + "\n"
    # Match the app's hash over the exact bytes it reads from the input file.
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
    if response_path.is_file():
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
    parser.add_argument("--poll", type=int, default=POLL_SECONDS_DEFAULT)
    parser.add_argument("--once", action="store_true", help="perform one poll and exit")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/name")
    if args.poll < 5:
        parser.error("--poll must be at least 5 seconds")
    if args.output is None:
        args.output = args.input
    repo_owner = args.repo.split("/", 1)[0]
    if repo_owner.casefold() != args.owner.casefold():
        parser.error("--owner must match the owner portion of --repo")

    try:
        identity = verify_private_repo(args.repo, args.owner)
        print(f"Authenticated as {identity}; private repo verified: {args.repo}.")
        print("Bridge forwards issue text only. It never runs issue content as code.")
        state = read_state(args.state)
        while True:
            try:
                for issue in sorted(list_issues(args.repo), key=lambda x: x.get("number", 0)):
                    process_issue(issue, args.repo, args.owner, args.input, args.output, state, args.state)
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
