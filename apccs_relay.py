"""Relay apccs jobs that Codex handed off to the Folder Agent's own queue.

When Codex is out of usage, Codex CI moves a job in the public apccs repository to
the `muse-lane` label (Owner, 17 Dec 2026: OpenCode is off and the Folder Agent is
the backup). This relay runs inside the phone bridge, with the phone's own GitHub
sign-in, so it needs no new key:

1. It takes the oldest waiting apccs job, checks it can go to DeepSeek (no legal
   text, no workflow files, names 1 to 32 files, short enough), and opens one
   `[Builder-Code]` job in the private bridge queue. The bridge then works it like
   any other job and opens a draft pull request in apccs.
2. It marks the apccs job `folder-agent-taken` and drops `muse-lane`, so Codex's
   reset doesn't build it a second time.
3. When the bridge job ends, it posts the pull request link on the apccs job, or
   marks the job `folder-agent-held` and gives `muse-lane` back, so Codex takes it
   after its reset. A job that can't go to DeepSeek is held the same way without
   ever being sent: it is never sent to another chatbot instead.

One job is in flight at a time. The bridge's own pacing still decides when the
chatbot is sent anything. Chatbot text is never copied to the public repository:
held jobs get a fixed reason, and built jobs get only the pull request link.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from job_protocol import (
    strip_attribution,
    CODE_TITLE_PREFIX,
    MAX_FILES,
    PROTOCOL,
    PROVIDER_CHAR_LIMITS,
    ProtocolError,
    validate_provider_content,
)

SOURCE = "someonee12345678-hue/apccs"
LANE = "muse-lane"
TAKEN = "folder-agent-taken"
HELD = "folder-agent-held"
SKIP = {"hold", "held", "blocked", "codex-failed", TAKEN, HELD}
PROVIDER = "DeepSeek"
STATE_FILE = "apccs-relay.json"
TICK_SECONDS = 300
GIVE_UP_SECONDS = 24 * 3600
# Paths the apccs guard refuses from builders; never sent as files to change.
PROTECTED = (".github/", "tools/", "runner/")
PROTECTED_FILES = {"AGENTS.md", "CLAUDE.md", "BUILDER_RUNBOOK.md", "PROJECTS.md"}
SAFE_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
PULL = re.compile(r"PR for review: (https://github\.com/someonee12345678-hue/apccs/pull/\d+)\b")
STAGE = re.compile(r"<!-- phone-bridge:(\d+):([a-z-]+):")
# Bridge stages after which the bridge does no more work on its own.
END_STAGES = {"failed", "invalid-job", "invalid-target", "blocked-content", "too-long", "phone-failed"}
REASONS = {
    "legal": "it has legal wording, and nothing legal goes to DeepSeek",
    "workflow": "it changes a workflow file",
    "research": "it is a research job, and the Folder Agent builds code",
    "no-files": "it names no files in backticks, and the chatbot can only see files it is sent",
    "many-files": f"it names more than {MAX_FILES} files",
    "too-long": "it is longer than DeepSeek takes in one message",
    "repository": "it is for another repository",
    "author": "its author can't write to apccs",
    "failed": "the chatbot's change couldn't be applied after three tries",
    "invalid-job": "the job couldn't be read",
    "invalid-target": "the job couldn't be read",
    "blocked-content": "it has legal wording, and nothing legal goes to DeepSeek",
    "phone-failed": "the phone couldn't send it",
    "timeout": "no result came back within a day",
}
MARKER = "<!-- folder-agent-relay:{number}:{kind} -->"


def labels(issue: dict[str, Any]) -> set[str]:
    """Inputs: a GitHub issue. Outputs: its label names. Errors: none."""
    return {x.get("name", "") for x in issue.get("labels") or [] if isinstance(x, dict)}


def named_files(body: str, tree: set[str]) -> tuple[list[str], bool]:
    """Pick the files a job names in backticks.

    Inputs: job body and every file path on apccs main.
    Outputs: (files to send, whether a workflow file is named). A path counts when it
    exists, or when its folder exists and it has an extension (a new file).
    Protected paths are left out; a `.github/` path marks a workflow change.
    Errors: none.
    """
    folders = {p.rsplit("/", 1)[0] for p in tree if "/" in p}
    found: list[str] = []
    workflow = False
    for raw in re.findall(r"`([^`\s]+)`", body):
        path = raw.strip().rstrip(".,:;")
        path = path[2:] if path.startswith("./") else path
        if not SAFE_PATH.fullmatch(path) or any(part in {"", ".", ".."} for part in path.split("/")):
            continue
        if path.startswith(".github/"):
            workflow = True
            continue
        if path.startswith(PROTECTED) or path in PROTECTED_FILES:
            continue
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        new_file = "." in path.rsplit("/", 1)[-1] and (folder in folders or folder == "")
        if (path in tree or (new_file and "/" in path)) and path not in found:
            found.append(path)
    return found, workflow


def check_job(issue: dict[str, Any], tree: set[str]) -> tuple[str | None, list[str], str]:
    """Decide whether an apccs job can go to the Folder Agent.

    Inputs: the apccs issue and apccs main's file list.
    Outputs: (hold reason key or None, files, prompt text).
    Errors: none.
    """
    body = strip_attribution(issue.get("body") or "").strip()
    title = issue.get("title") or ""
    task = re.split(r"^---\r?$", body, maxsplit=1, flags=re.M)[0]
    repos = re.findall(r"^Repository:\s*(\S+)\s*$", task, re.M)
    if repos and repos != [SOURCE]:
        return "repository", [], body
    try:
        validate_provider_content(PROVIDER, title, body)
    except ProtocolError:
        return "legal", [], body
    files, workflow = named_files(body, tree)
    if workflow:
        return "workflow", files, body
    if re.search(r"\bresearch\b", title, re.I) and not re.search(r"\bcode\b", title, re.I):
        return "research", files, body
    if not files:
        return "no-files", files, body
    if len(files) > MAX_FILES:
        return "many-files", files, body
    if len(body) > PROVIDER_CHAR_LIMITS[PROVIDER]:
        return "too-long", files, body
    return None, files, body


def envelope(number: int, title: str, files: list[str], prompt: str) -> tuple[str, str]:
    """Inputs: apccs job number, its title, files and prompt.
    Outputs: (title, body) of one Folder Agent code job.
    Errors: none."""
    head = f"{CODE_TITLE_PREFIX}apccs #{number} "
    lines = [PROTOCOL, "TASK: code", f"PROVIDER: {PROVIDER}", f"TARGET: {SOURCE}",
             "FILES: " + ", ".join(files), "READY: no", "", "PROMPT:",
             f"This is job #{number} in {SOURCE}. Change only the listed files.", "", prompt]
    return (head + title)[:120], "\n".join(lines)


class ApccsRelay:
    """Moves one handed-off apccs job at a time into the bridge queue and back."""

    def __init__(self, gh: Callable[..., str], gh_json: Callable[..., Any], folder: Path,
                 bridge_repo: str, owner: str, can_write: Callable[[str, str, str], bool],
                 clock: Callable[[], float] = time.time) -> None:
        """Inputs: gh and gh_json runners, the shared folder, queue repo, owner, a write-access
        check and a clock. Outputs: a relay. Errors: none."""
        self.gh, self.gh_json, self.bridge, self.owner = gh, gh_json, bridge_repo, owner
        self.can_write, self.clock = can_write, clock
        self.path = folder / STATE_FILE
        self.next_at = 0.0

    def load(self) -> dict[str, Any]:
        """Inputs: none. Outputs: saved relay state. Errors: none; a bad file starts empty."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"jobs": {}}
        return data if isinstance(data.get("jobs"), dict) else {"jobs": {}}

    def save(self, data: dict[str, Any]) -> None:
        """Inputs: relay state. Outputs: state written beside the bridge's files. Errors: OSError."""
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        temp.replace(self.path)

    def comment_once(self, number: int, kind: str, text: str) -> None:
        """Inputs: apccs job number, marker kind, comment text.
        Outputs: one comment with that marker. Errors: BridgeError from gh."""
        marker = MARKER.format(number=number, kind=kind)
        bodies = self.gh(["api", "--paginate", f"repos/{SOURCE}/issues/{number}/comments",
                          "--jq", ".[].body"])
        if marker not in bodies:
            self.gh(["api", "-X", "POST", f"repos/{SOURCE}/issues/{number}/comments",
                     "-f", f"body={text}\n\n{marker}"])

    def label(self, number: int, add: list[str], remove: list[str]) -> None:
        """Inputs: apccs job number, labels to add and to remove.
        Outputs: labels changed. Errors: BridgeError from gh when adding fails."""
        for name in add:
            self.gh(["api", "-X", "POST", f"repos/{SOURCE}/labels", "-f", f"name={name}",
                     "-f", "color=0e8a16"], check=False)
            self.gh(["api", "-X", "POST", f"repos/{SOURCE}/issues/{number}/labels",
                     "-f", f"labels[]={name}"])
        for name in remove:
            self.gh(["api", "-X", "DELETE", f"repos/{SOURCE}/issues/{number}/labels/{name}"],
                    check=False)

    def hold(self, number: int, reason: str) -> None:
        """Inputs: apccs job number and a REASONS key.
        Outputs: job marked held and handed back to Codex's queue. Errors: BridgeError."""
        self.comment_once(number, "held", f"The Folder Agent can't build this job: {REASONS[reason]}. "
                          "It stays in the Codex queue and goes back to Codex after Codex's usage resets.")
        self.label(number, [HELD, LANE], [TAKEN])

    def follow(self, number: str, job: dict[str, Any]) -> None:
        """Inputs: apccs job number and its relay record. Outputs: result posted when the bridge
        job ended. Errors: BridgeError from gh."""
        bodies = self.gh(["api", "--paginate", f"repos/{self.bridge}/issues/{job['bridge']}/comments",
                          "--jq", ".[].body"])
        pulls = PULL.findall(bodies)
        stages = [stage for n, stage in STAGE.findall(bodies) if n == str(job["bridge"])]
        ended = [stage for stage in stages if stage in END_STAGES]
        if pulls:
            self.comment_once(int(number), "built",
                              f"The Folder Agent built this as a draft pull request: {pulls[-1]}")
            job.update(status="built", pull=pulls[-1])
        elif ended or self.clock() - job["at"] > GIVE_UP_SECONDS:
            self.hold(int(number), ended[-1] if ended else "timeout")
            self.gh(["api", "-X", "PATCH", f"repos/{self.bridge}/issues/{job['bridge']}",
                     "-f", "state=closed"], check=False)
            job.update(status="held")

    def take(self, data: dict[str, Any]) -> None:
        """Inputs: relay state. Outputs: the oldest waiting apccs job sent or held.
        Errors: BridgeError from gh."""
        issues = self.gh_json(["api", "--method", "GET", f"repos/{SOURCE}/issues", "-f", "state=open",
                               "-f", f"labels={LANE}", "-f", "sort=created", "-f", "direction=asc",
                               "-F", "per_page=100"])
        waiting = [i for i in issues if isinstance(i, dict) and "pull_request" not in i
                   and not labels(i) & SKIP and str(i.get("number")) not in data["jobs"]]
        if not waiting:
            return
        issue = waiting[0]
        number = int(issue["number"])
        author = (issue.get("user") or {}).get("login", "")
        tree = self.gh_json(["api", f"repos/{SOURCE}/git/trees/main?recursive=1"])
        paths = {row["path"] for row in tree.get("tree", []) if row.get("type") == "blob"}
        reason, files, prompt = check_job(issue, paths)
        if reason is None and not self.can_write(SOURCE, author, self.owner):
            reason = "author"
        if reason:
            self.hold(number, reason)
            data["jobs"][str(number)] = {"status": "held", "reason": reason, "at": self.clock()}
            return
        title, body = envelope(number, issue.get("title") or "", files, prompt)
        made = self.gh_json(["api", "-X", "POST", f"repos/{self.bridge}/issues",
                             "-f", f"title={title}", "-f", f"body={body}"])
        data["jobs"][str(number)] = {"status": "sent", "bridge": int(made["number"]),
                                     "at": self.clock(), "files": len(files)}
        self.save(data)
        self.label(number, [TAKEN], [LANE])
        self.comment_once(number, "taken", "The Folder Agent took this job. It sends it to DeepSeek on "
                          f"the phone with {len(files)} file(s) and opens a draft pull request here.")

    def tick(self) -> None:
        """Inputs: none. Outputs: at most one job followed up or taken every TICK_SECONDS.
        Errors: BridgeError and OSError propagate to the bridge loop, which logs them."""
        if self.clock() < self.next_at:
            return
        self.next_at = self.clock() + TICK_SECONDS
        data = self.load()
        live = [(n, j) for n, j in data["jobs"].items() if j.get("status") == "sent"]
        for number, job in live:
            self.follow(number, job)
        self.save(data)
        if not any(j.get("status") == "sent" for j in data["jobs"].values()):
            self.take(data)
            self.save(data)
