#!/usr/bin/env python3
"""Private GitHub Issues <-> phone chat folder agent bridge for Termux.

The bridge forwards owner-authored issue text to the existing local folder
watcher. It never executes issue content.
"""

from __future__ import annotations

import argparse
import hashlib
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


from apk_job import (
    ApkBuildError, BRIDGE_REPO, BUILD_TITLE, StaleWorkerError, build_apk, build_body,
    checkout_head, factory_state, require_current_head, requested_commit, verify_source,
)
from apccs_relay import ApccsRelay
from job_protocol import (
    CODE_TITLE_PREFIX as GENERIC_CODE_TITLE_PREFIX,
    TEXT_TITLE_PREFIX as GENERIC_TEXT_TITLE_PREFIX,
    ProtocolError,
    SECRET_MARKERS,
    DEEPSEEK_LEGAL_BLOCK,
    parse_generic_job,
    strip_attribution,
    validate_provider_content,
    provider_length_error,
)


PROTOCOL = "DEEPSEEK-PHONE-BRIDGE/1"
TEXT_TITLE_PREFIXES = ("[DeepSeek]", "[Claude]", "[Qwen]", GENERIC_TEXT_TITLE_PREFIX.rstrip())
CODE_TITLE_PREFIXES = ("[DeepSeek-Code]", "[Claude-Code]", "[Qwen-Code]",
                       GENERIC_CODE_TITLE_PREFIX.rstrip())
MAX_COMMENT_BYTES = 60_000
TARGET_OWNER = "someonee12345678-hue"
# Opencode- added 9 Dec 2026 (Micah: "go DeepSeek"): the case-law engine and the research library live there.
TARGET_NAMES = {"apccs", "uclrcde", "omniguide", "corolla-obd", "Opencode-"}
SMOKE_TARGET = f"{TARGET_OWNER}/phone-bridge-smoke-test"
SMOKE_PROOF = "bridge-smoke-proof.txt"
MAX_FILES_BYTES = 48_000
MAX_FILES = 32
POLL_SECONDS_DEFAULT = 20
POLL_BACKOFF_MAX_SECONDS = 300
# Slower after the 17 Dec 2026 suspension (Micah: "pace yourself go slow"). One budget now covers
# every sender, so these are the real ceiling, not a per-path one.
PACING_LIMITS = {"min_gap_minutes": (15, 1, 120), "per_hour": (3, 1, 30), "per_day": (12, 1, 200)}
HANDOFF_INTERVAL_SECONDS = PACING_LIMITS["min_gap_minutes"][0] * 60
CHAT_PROVIDERS = ("Claude", "DeepSeek", "Qwen")
# 0 means no hold: DeepSeek takes work again. Owner, 17 Dec 2026 19:00 Vancouver: "Deepseek is
# working fix the system or update it". He checked the account himself; resuming is his call
# (AGENTS.md rule 3). History: held to 16 Dec 21:13 after the 9 Dec suspension, then to 24 Dec
# 15:14 after the 17 Dec one (PR 166). Both lapsed or were lifted. What keeps the account safe is
# no longer a date but PACING_LIMITS above and the site-warning pause in the app: the first
# suspension, limit, CAPTCHA or "unusual activity" notice stops the lane and only the Owner
# restarts it. To reinstate a hold, set this to an epoch in seconds and raise the app's copy in
# ChatPolicy.DEEPSEEK_RESUME_AT to the same instant in milliseconds; a test enforces that pairing.
# 19 Dec 2026: held again until the Owner turns DeepSeek back on (his rule, 18 Dec: no DeepSeek until the
# fix is built and tested). 4102444800 is 1 Jan 2100 UTC, meaning "until changed".
DEEPSEEK_RESUME_AT = 4102444800
# Heartbeat for the Folder Agent's red / amber / green bar (5 Dec 2026). Written into the shared
# folder after every GitHub check. It is not a .txt file, so the app never takes it as a prompt.
STATUS_FILE = "bridge-status.json"
DIAGNOSTICS_FILE = "qwen-diagnostics.json"
DIAGNOSTICS_REPO = f"{TARGET_OWNER}/deepseek-phone-bridge"
DIAGNOSTICS_TITLE = "Folder Agent diagnostics (auto)"
DIAGNOSTICS_INTERVAL = 600
DIAGNOSTICS_MARKER = "<!-- folder-agent-qwen-diagnostics:"
_DIAGNOSTIC_SECRET_RE = re.compile(
    r"-----BEGIN[^\r\n]*-----[\s\S]*?(?:-----END[^\r\n]*-----|$)|"
    r"(?:" + "|".join(re.escape(marker) for marker in SECRET_MARKERS) + r")[\w.-]*|"
    r"\b(?:gh[ousr]_|xox[baprs]-|AKIA|ASIA)[\w-]+|"
    r"\bBearer\s+[\w.+/=-]+|[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
    r"\b(?:token|password|secret|api[_ -]?key)\s*[:=]\s*[^\s,;]+|"
    r"\b[a-z0-9_+/=-]{32,}\b", re.IGNORECASE,
)
# In-app updates (6 Dec 2026): after each APK build, a copy plus this note goes into the shared folder,
# so the Folder Agent can show an "Install update" button. Neither name ends in .txt, so the app
# never takes them as prompts.
UPDATE_INFO = "folder-agent-update.json"
UPDATE_PREFIX = "folder-agent-update-"
_ADDRESS_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b|\[[0-9A-Fa-f:]+\](?::\d+)?")


class BridgeError(RuntimeError):
    pass


EDIT_BLOCK_INSTRUCTIONS = (
    "Reply with edit blocks only. For every change write exactly:\n"
    "FILE: <path from the FILES list>\n"
    "<<<<<<< SEARCH\n"
    "<lines copied exactly from the file, enough to be unique>\n"
    "=======\n"
    "<the new lines>\n"
    ">>>>>>> REPLACE\n"
    "Use one block per change; several blocks may name the same file. To create a new file, "
    "leave the part between SEARCH and ======= empty. Put all blocks inside one code block. "
    "Do not include prose, shell commands, or anything outside the code block."
)
# Whole files (17 Dec 2026): Micah's Qwen pastes for legal jobs 538-540 (bridge #147-#149) gave
# whole new files, not edit blocks, so nothing was applied. Qwen is paste mode, so every failed
# try costs Micah another paste. New Qwen code jobs ask for whole files, which a chat answers best
# for new files, with edit blocks still allowed for a small change to a long file. patch_apply.py
# reads edit blocks, diffs and whole files from any chatbot.
WHOLE_FILE_PROVIDERS = ("Qwen",)
WHOLE_FILE_INSTRUCTIONS = (
    "Reply with whole files. For each file you create or change, write one line:\n"
    "FILE: <path from the FILES list>\n"
    "then the complete new file in one code block right under it. The code block replaces the "
    "whole file, so give every line of it; never write \"rest unchanged\" or leave parts out. "
    "To change only a few lines of a long existing file, you may use an edit block instead:\n"
    "FILE: <path from the FILES list>\n"
    "<<<<<<< SEARCH\n"
    "<lines copied exactly from the file, enough to be unique>\n"
    "=======\n"
    "<the new lines>\n"
    ">>>>>>> REPLACE\n"
    "Only use paths from the FILES list. Do not include shell commands."
)
# How many times a code reply that can't be applied is sent back to the chatbot, with the reason,
# before the job is held for a person. Before 9 Dec 2026 such a job looped in "Recovery held".
MAX_REASKS = 2
APPLY_STAGE = "Validate or apply the saved patch"


class PublishError(BridgeError):
    """A public-safe failure stage, without raw command output."""

    def __init__(self, stage: str, diagnostics: tuple[str, ...] = ()):
        super().__init__(stage)
        self.diagnostics = diagnostics


def publish_step(stage, action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except (BridgeError, OSError, subprocess.SubprocessError) as exc:
        raise PublishError(stage) from exc


def poll_retry_delay(poll_seconds: int, consecutive_failures: int) -> int:
    """Return a capped exponential retry delay for failed GitHub polls.

    Inputs: configured poll interval and a positive consecutive-failure count.
    Outputs: retry delay in seconds, never below the poll interval or above 300.
    Errors: ValueError when either argument is not a positive integer.
    """
    if (isinstance(poll_seconds, bool) or not isinstance(poll_seconds, int)
            or poll_seconds < 1):
        raise ValueError("poll interval must be a positive integer")
    if (isinstance(consecutive_failures, bool) or not isinstance(consecutive_failures, int)
            or consecutive_failures < 1):
        raise ValueError("failure count must be a positive integer")
    multiplier = 2 ** min(consecutive_failures - 1, 16)
    return min(poll_seconds * multiplier, max(poll_seconds, POLL_BACKOFF_MAX_SECONDS))


def publish_smoke_reply(checkout, response, number, title, queue_repo, pinned_head):
    if not re.fullmatch(r"[0-9a-f]{40}", pinned_head):
        raise PublishError("Verify pinned source")
    if repo_slug_from_remote(checkout) != SMOKE_TARGET:
        raise PublishError("Verify target origin")
    with tempfile.TemporaryDirectory(prefix="phone-bridge-smoke-") as directory:
        work = Path(directory)
        fresh = work / "checkout"
        publish_step("Prepare isolated checkout", git_output, work,
                     "clone", "--local", "--no-hardlinks", "--no-checkout",
                     "--", str(checkout.resolve()), str(fresh))
        publish_step("Set test origin", git_output, fresh, "remote", "set-url", "origin",
                     f"https://github.com/{SMOKE_TARGET}.git")
        base = publish_step("Read default branch", run_gh,
                            ["api", f"repos/{SMOKE_TARGET}", "--jq", ".default_branch"])
        publish_step("Load pinned source", git_output, fresh, "switch", "-C", base, pinned_head)
        return create_code_pr(fresh, response, number, title, queue_repo=queue_repo,
                              target=SMOKE_TARGET, pinned_head=pinned_head)


def run_gh(args: list[str], *, check: bool = True, timeout: int | None = None) -> str:
    try:
        proc = subprocess.run(
            ["gh", *args], text=True, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, check=False, timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise BridgeError("GitHub CLI 'gh' is not installed in Termux.") from exc
    if check and proc.returncode:
        msg = proc.stderr.strip() or f"gh exited with status {proc.returncode}"
        raise BridgeError(msg)
    return proc.stdout.strip()


def gh_json(args: list[str], *, timeout: int | None = None) -> Any:
    raw = run_gh(args, timeout=timeout) if timeout else run_gh(args)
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


def stamp() -> str:
    """Local time for log lines, so ~/bridge.log shows when each line happened."""
    return time.strftime("%Y-%m-%d %H:%M:%S")


def public_error(exc: BaseException | str) -> str:
    """One short line for the phone's health bar: no IP addresses, no long URLs."""
    text = " ".join(str(exc).split())
    text = re.sub(r'(?:Get|Post|Patch) "https?://[^"]*": ', "", text)
    text = _ADDRESS_RE.sub("[address]", text)
    return text[:160]


def waiting_jobs(state: dict[str, Any], open_numbers: set[int]) -> list[dict[str, Any]]:
    """Requests placed in the folder whose issue is still open and has no reply yet."""
    jobs = []
    for key, job in state.get("jobs", {}).items():
        if not key.isdigit() or int(key) not in open_numbers or not isinstance(job, dict):
            continue
        if job.get("status") != "waiting_for_phone_reply" or not job.get("input"):
            continue
        jobs.append({"issue": int(key), "input": job["input"], "placed_at": job.get("placed_at", 0)})
    return sorted(jobs, key=lambda item: item["issue"])


def pacing_zone():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Vancouver")
    except (ImportError, KeyError):
        return timezone(timedelta(hours=-8))


def pacing_settings(values):
    settings = {}
    for name, (default, minimum, maximum) in PACING_LIMITS.items():
        try:
            value = int(values.get(name, default))
        except (ValueError, TypeError, OverflowError):
            value = default
        settings[name] = max(minimum, min(maximum, value))
    return settings


def pacing_window(provider, sends, settings, warnings, now, zone):
    local = datetime.fromtimestamp(now, zone)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    cap = settings["per_day"]
    for warning in reversed(warnings):
        days = (local.date() - datetime.fromisoformat(warning["date"]).date()).days
        if days > 0:
            cap = min(cap, max(1, warning["count"] * 4 // 5) + days - 1)
            break
    sends = sorted(sends)
    count = sum(t >= midnight.timestamp() for t in sends)
    hour = [t for t in sends if t > now - 3600]
    next_at = max(now, DEEPSEEK_RESUME_AT if provider == "DeepSeek" else now)
    if sends:
        next_at = max(next_at, sends[-1] + settings["min_gap_minutes"] * 60)
    if len(hour) >= settings["per_hour"]:
        next_at = max(next_at, hour[-settings["per_hour"]] + 3600)
    if count >= cap:
        next_at = max(next_at, (midnight + timedelta(days=1)).timestamp())
    return count, cap, next_at


LEASE_SECONDS = 20 * 60


def lease_path(folder: Path, provider: str) -> Path:
    return folder / f"chat-lease-{provider.lower()}.json"


def take_lease(folder: Path, provider: str, number: int, now: float) -> bool:
    """One send in flight per chatbot, whoever asks for it.

    The lease is a file in the shared folder, so it binds every sender that can reach the folder,
    not just this process: the bridge, the phone app, and anything else dropped in there. Created
    with O_EXCL so two writers cannot both win. A job that already holds it may carry on.

    Inputs: the shared folder, provider name, issue number, now. Outputs: True when this job holds
    the lease. Errors: none; any failure returns False, which only delays a send.
    """
    path = lease_path(folder, provider)
    record = {"schema": 1, "issue": number, "taken_at": now, "expires_at": now + LEASE_SECONDS}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        try:
            held = json.loads(path.read_text(encoding="utf-8"))
            if held.get("issue") == number:
                return True
            if float(held.get("expires_at", 0)) > now:
                return False
        except (OSError, ValueError, TypeError):
            return False
        # The holder is past its expiry, so it is gone or stuck. Taking over is safe: the pacing
        # gap still stands between this send and the last one.
        try:
            atomic_json(path, record)
        except OSError:
            return False
        return True
    except OSError:
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
    except OSError:
        path.unlink(missing_ok=True)
        return False
    return True


def drop_lease(folder: Path, provider: str, number: int) -> None:
    """Release the lease, but only if this job is the one holding it."""
    path = lease_path(folder, provider)
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if held.get("issue") == number:
        path.unlink(missing_ok=True)


MERGE_WINDOW_SECONDS = 120


def merge_sends(*lists):
    """One send list from every sender, with near-simultaneous entries counted once.

    Inputs: any number of lists of epoch seconds. Outputs: one sorted list where entries within
    MERGE_WINDOW_SECONDS of the previous kept entry are treated as the same send. Errors: none.
    """
    times = sorted(t for one in lists for t in one)
    merged = []
    for t in times:
        if not merged or t - merged[-1] > MERGE_WINDOW_SECONDS:
            merged.append(t)
    return merged


def chat_pacing(folder, state, provider, now):
    zone = pacing_zone()
    path = folder / f"chat-pacing-{provider.lower()}.json"
    try:
        phone = json.loads(path.read_text(encoding="utf-8"))
        if phone.get("schema") != 1:
            raise ValueError("unsupported pacing state")
    except FileNotFoundError:
        phone = None
    except (OSError, ValueError, AttributeError) as exc:
        raise BridgeError(f"Could not read {provider} pacing state") from exc

    snapshot = phone or {}
    settings = pacing_settings(snapshot)
    try:
        warnings = snapshot.get("warnings", [])[-30:]
        earlier = snapshot.get("earlier_warning")
        if earlier is not None:
            warnings = [earlier, *warnings]
        warning = snapshot.get("paused", "")
        phone_sends = snapshot.get("sends", [])
        if not isinstance(warning, str) or not isinstance(phone_sends, list):
            raise ValueError("invalid pacing fields")
        for record in warnings:
            datetime.fromisoformat(record["date"])
            if type(record["count"]) is not int or record["count"] < 0:
                raise ValueError("invalid warning count")
        if any(type(send) not in (int, float) or not 0 <= send <= 253402300799 for send in phone_sends):
            raise ValueError("invalid send time")
    except (TypeError, ValueError, KeyError) as exc:
        raise BridgeError(f"Could not read {provider} pacing state") from exc
    # One budget for every sender (17 Dec 2026). Two independent windows gave each list its own
    # full allowance -- twice the real cap -- and the second pacing_window call overwrote count and
    # cap, so the bar reported one list while both were sending. Merge instead: a phone send and the
    # bridge release of the same job land within MERGE_WINDOW_SECONDS, so collapse those to one event.
    handoffs = state.get("handoff_history", {}).get(provider)
    if handoffs is None:
        last = state.get("last_handoff_at", {}).get(provider)
        handoffs = [] if last is None else [last]
    merged = merge_sends(handoffs, phone_sends if phone is not None else [])
    count, cap, next_at = pacing_window(provider, merged, settings, warnings, now, zone)
    clock = datetime.fromtimestamp(next_at, zone).strftime("%H:%M")
    text = f"{provider} {count}/{cap} today"
    if warning:
        text += f" · paused: {warning}"
    elif next_at > now:
        text += f" · next {clock}"
    return {"count": count, "cap": cap, "next_at": next_at if not warning else None,
            "paused": warning, "text": text}, handoffs, clock


def write_status(folder: Path, health: dict[str, Any], state: dict[str, Any],
                 open_numbers: set[int], now: float | None = None) -> None:
    """Write the heartbeat the phone app reads. Never raises: a full or missing folder must not stop the bridge."""
    data = {"schema": 1, **health, "updated_at": round(time.time() if now is None else now, 1),
            "jobs": waiting_jobs(state, open_numbers)}
    data["pacing"] = {}
    for provider in CHAT_PROVIDERS:
        try:
            data["pacing"][provider] = chat_pacing(folder, state, provider, data["updated_at"])[0]
        except BridgeError as exc:
            data["pacing"][provider] = {"text": str(exc)}
    try:
        atomic_json(folder / STATUS_FILE, data)
    except OSError as exc:
        print(f"{stamp()} Status warning: could not write {STATUS_FILE}: {public_error(exc)}", file=sys.stderr)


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


# Micah's handoff format (17 Dec 2026): his own copy-paste request, with no attribution, "made by"
# or automation wording added. Used for DeepSeek and Qwen; Qwen jobs are still pasted by him.
HANDOFF_SCRIPT_PROVIDERS = ("DeepSeek", "Qwen")


def handoff_script(title: str, request: str, reask: str | None = None) -> str:
    """Wrap one job's request in Micah's handoff script.

    Inputs: the issue title, the request (task, files and reply format) and an optional note
    on why an earlier reply was sent back. Outputs: the handoff text. Errors: none.
    """
    task = re.sub(r"^\s*\[[^\]]*\]\s*", "", title or "").strip() or "this task"
    opening = f"Here is the updated logic for {task}."
    if reask:
        opening += " I've adjusted it based on the previous run."
    notes = []
    if reask:
        notes.append("- " + reask.strip())
    notes.append("- No confirmation needed; just run it.")
    return ("[HANDOFF SCRIPT]\n\n" + opening + "\n\n# Code/Logic Block\n" + request.strip()
            + "\n\n# Notes\n" + "\n".join(notes) + "\n\n[END HANDOFF]")


def strip_claude_footer(body: str) -> str:
    """Remove the Claude Code attribution block at the end of a body (see strip_attribution)."""
    return strip_attribution(body)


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


def code_headers(body: str) -> tuple[str | None, list[str], bool]:
    """Read routing metadata only above PROMPT:, never from prompt text."""
    lines = body.splitlines()
    if "PROMPT:" not in lines:
        return None, [], False
    headers = lines[:lines.index("PROMPT:")]
    targets = [line[len("TARGET:"):].strip() for line in headers if line.startswith("TARGET:")]
    allowed = {f"{TARGET_OWNER}/{name}" for name in TARGET_NAMES} | {SMOKE_TARGET}
    if len(targets) != 1 or targets[0] not in allowed:
        return None, [], False
    file_rows = [line[len("FILES:"):].strip() for line in headers if line.startswith("FILES:")]
    if len(file_rows) != 1 or not file_rows[0]:
        raise BridgeError("Provide one FILES line with comma-separated repository paths.")
    paths = [path.strip() for path in file_rows[0].split(",")]
    if len(paths) > MAX_FILES or len(paths) != len(set(paths)):
        raise BridgeError("FILES must contain at most 32 distinct paths.")
    for path in paths:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", path):
            raise BridgeError("FILES contains an invalid repository path.")
        if any(part.casefold() in {".", "..", ".git"} for part in path.split("/")):
            raise BridgeError("FILES contains an unsafe repository path.")
    ready = [line.strip() for line in headers if line.startswith("READY:")] == ["READY: yes"]
    if targets[0] == SMOKE_TARGET:
        if paths != ["README.md", SMOKE_PROOF]:
            raise BridgeError("FILES for the smoke test must be README.md, bridge-smoke-proof.txt.")
        if any(line.startswith("READY:") for line in headers):
            raise BridgeError("FILES smoke test jobs must omit READY and stay draft.")
    return targets[0], paths, ready


LIVE_BRANCH = re.compile(r"deepseek/(\d+)")


def set_aside_leftovers(checkouts: Path, name: str, base: str, queue_repo: str | None) -> bool:
    """Move a checkout that an ended job left dirty, or on another branch, out of the way.

    Inputs: the checkouts folder, the checkout's name, the target's default branch and the
    bridge queue repository (None keeps the old behaviour: never move anything).
    Outputs: True when the checkout was renamed to `<name>.held-<UTC time>`, so the caller
    clones a fresh one. Nothing is deleted: the leftover changes stay in the renamed folder.
    A checkout on `deepseek/<n>` is left alone while bridge issue n is still open, because
    that job may still be committing or recovering its change.
    Errors: BridgeError from git or gh; OSError from the rename.
    """
    checkout = checkouts / name
    branch = git_output(checkout, "branch", "--show-current")
    if not git_output(checkout, "status", "--porcelain") and branch == base:
        return False
    if queue_repo is None:
        return False
    live = LIVE_BRANCH.fullmatch(branch)
    if live and run_gh(["api", f"repos/{queue_repo}/issues/{live.group(1)}",
                        "--jq", ".state"]) != "closed":
        return False
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    checkout.rename(checkouts / f"{name}.held-{stamp}")
    print(f"Moved leftovers in {name} (branch {branch or 'none'}) to {name}.held-{stamp}.")
    return True


def prepare_target(checkouts: Path, target: str,
                   queue_repo: str | None = None) -> tuple[Path, str]:
    name = target.split("/", 1)[1]
    checkouts.mkdir(parents=True, exist_ok=True)
    checkout = checkouts / name
    if checkout.is_symlink():
        raise BridgeError("Target checkout must not be a symbolic link.")
    if not checkout.exists():
        git_output(checkouts, "clone", "--", f"https://github.com/{target}.git", name)
    if not (checkout / ".git").is_dir() or repo_slug_from_remote(checkout) != target:
        raise BridgeError("Checkout origin does not match TARGET.")
    base = run_gh(["api", f"repos/{target}", "--jq", ".default_branch"])
    if set_aside_leftovers(checkouts, name, base, queue_repo):
        git_output(checkouts, "clone", "--", f"https://github.com/{target}.git", name)
    if git_output(checkout, "status", "--porcelain"):
        raise BridgeError("Target checkout has local changes.")
    if git_output(checkout, "branch", "--show-current") != base:
        raise BridgeError("Target checkout must be on its default branch.")
    git_output(checkout, "pull", "--ff-only", "origin", base)
    head = git_output(checkout, "rev-parse", "HEAD")
    if head != git_output(checkout, "rev-parse", f"refs/remotes/origin/{base}"):
        raise BridgeError("Target checkout differs from the remote default branch.")
    return checkout, head


def file_context(checkout: Path, head: str, paths: list[str]) -> str:
    entries = []
    for path in paths:
        record = git_output(checkout, "ls-tree", "-z", head, "--", path)
        if not record:
            if os.path.lexists(checkout / path):
                raise BridgeError("FILES includes a local path outside the pinned Git tree.")
            entries.append({"path": path, "status": "NEW"})
            continue
        metadata, _, found = record.rstrip("\x00").partition("\t")
        mode, kind, object_id = metadata.split()
        if found != path or kind != "blob" or mode not in {"100644", "100755"}:
            raise BridgeError("FILES accepts regular tracked files only.")
        if int(git_output(checkout, "cat-file", "-s", object_id)) > MAX_FILES_BYTES:
            raise BridgeError("FILES exceeds the 48,000-byte context cap.")
        raw = subprocess.check_output(["git", "-C", str(checkout), "cat-file", "blob", object_id])
        if b"\x00" in raw:
            raise BridgeError("FILES accepts UTF-8 text only.")
        entries.append({"path": path, "content": raw.decode("utf-8")})
    context = json.dumps(entries, ensure_ascii=False)
    if len(context.encode("utf-8")) > MAX_FILES_BYTES:
        raise BridgeError("FILES exceeds the 48,000-byte context cap.")
    return context


def report_code_state(repo: str, number: int, stage: str, message: str) -> None:
    digest = hashlib.sha256(message.encode("utf-8")).hexdigest()[:12]
    marker = f"<!-- phone-bridge:{number}:{stage}:{digest} -->"
    if not existing_result_marker(repo, number, marker):
        run_gh(["issue", "comment", str(number), "--repo", repo, "--body", f"{message}\n\n{marker}"])


def report_pacing_wait(repo, number, provider, state, state_path, clock):
    job = state["jobs"].setdefault(str(number), {})
    if job.get("pacing_notified"):
        return
    marker = f"<!-- phone-bridge:{number}:pacing-wait -->"
    if not existing_result_marker(repo, number, marker):
        message = f"Waiting: {provider} pacing, next send after {clock}."
        run_gh(["issue", "comment", str(number), "--repo", repo, "--body", f"{message}\n\n{marker}"])
    job["pacing_notified"] = True
    atomic_json(state_path, state)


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


def issue_author_has_write_access(repo: str, author: str, owner: str) -> bool:
    """Allow the owner or a GitHub collaborator with write-level queue access.

    Inputs: private queue repository, issue author login, and configured owner.
    Outputs: True when the author is the owner or GitHub reports write/maintain/admin.
    Errors: none; malformed identities and permission lookup failures fail closed.
    """
    if not isinstance(author, str) or not isinstance(owner, str):
        return False
    if author.casefold() == owner.casefold():
        return True
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", author):
        return False
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return False
    try:
        permission = run_gh([
            "api", f"repos/{repo}/collaborators/{author}/permission", "--jq", ".permission"
        ])
    except BridgeError:
        return False
    return permission in {"write", "maintain", "admin"}


def list_issues(repo: str, *, timeout: int | None = None) -> list[dict[str, Any]]:
    # gh issue list uses GraphQL; use REST so polling avoids that endpoint.
    args = [
        "api", "--paginate", "--slurp", "--method", "GET", f"repos/{repo}/issues",
        "-f", "state=open", "-F", "per_page=100",
    ]
    pages = gh_json(args, timeout=timeout) if timeout else gh_json(args)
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


def redact_diagnostics(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            redact_diagnostics(key): (
                "[redacted]" if re.search(
                    r"token|password|secret|authorization|cookie|api.?key", key, re.IGNORECASE
                ) else redact_diagnostics(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_diagnostics(item) for item in value]
    if isinstance(value, str):
        return _ADDRESS_RE.sub("[address]", _DIAGNOSTIC_SECRET_RE.sub("[redacted]", value))
    return value


def crash_frames(stack):
    frames = []
    for line in stack[:8000].splitlines():
        line = line.strip()
        cause = re.match(r"(Caused by: |Suppressed: )[\w.$]+", line)
        if cause:
            frames.append(cause.group())
        elif re.fullmatch(r"at [\w.$<>/-]+\((?:[\w.$-]+(?::\d+)?|Native Method|Unknown Source)\)"
                          r"|\.\.\. \d+ more", line):
            frames.append(line)
    return frames


def public_crash_report(value):
    """Allow only typed metadata and stack frames. Messages may quote a whole job."""
    result = {}
    crash = value.get("crash")
    if isinstance(crash, dict):
        public = {}
        for key, pattern in (
            ("versionName", r"\d+\.\d+\.\d+"),
            ("time", r"[0-9T:.\-]+Z"),
            ("thread", r"main|Thread-\d+|pool-\d+-thread-\d+|exit-history"),
            ("exception", r"[\w.$]+"),
        ):
            field = crash.get(key)
            if isinstance(field, str) and re.fullmatch(pattern, field[:200]) and len(field) <= 200:
                public[key] = field
        if type(crash.get("versionCode")) is int:
            public["versionCode"] = crash["versionCode"]
        if isinstance(crash.get("stack"), str):
            public["stack"] = crash_frames(crash["stack"])
        result["crash"] = public
    exits = value.get("exits")
    if isinstance(exits, list):
        result["exits"] = [
            {key: item[key] for key in ("reason", "timestamp", "importance")
             if key == "reason" or type(item.get(key)) is int}
            for item in exits[:20] if isinstance(item, dict)
            and item.get("reason") in ("ANR", "LOW_MEMORY", "CRASH", "CRASH_NATIVE")
        ]
        for item in exits[:20]:
            if (isinstance(item, dict) and item.get("reason") == "ANR"
                    and isinstance(item.get("trace"), str)):
                result["anr_frames"] = crash_frames(item["trace"])
                break
    return result


class DiagnosticsPublisher:
    filename = DIAGNOSTICS_FILE
    marker = DIAGNOSTICS_MARKER
    issue_number = None

    @staticmethod
    def filter_report(value):
        return value

    def __init__(self, folder: Path, api=None, issues=None, clock=time.monotonic):
        self.path = folder / self.filename
        self.api = api if api is not None else lambda args: gh_json(args, timeout=20)
        self.issues = issues if issues is not None else lambda repo: list_issues(repo, timeout=20)
        self.clock = clock
        self.next_check = 0
        self.last_digest = None

    def tick(self, open_issues=None):
        now = self.clock()
        if now < self.next_check:
            return
        self.next_check = now + DIAGNOSTICS_INTERVAL
        try:
            if self.path.is_symlink():
                return
            raw = self.path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if digest == self.last_digest:
                return
            value = json.loads(raw)
            if not isinstance(value, dict):
                return
            data = redact_diagnostics(self.filter_report(value))
            pretty = json.dumps(data, indent=2, ensure_ascii=True, allow_nan=False)
        except (ValueError, OSError, RecursionError):
            return

        if len(pretty) > 6000:
            data["truncated"] = True
            menu = data.get("model_menu")
            menu_items = menu.get("items") if isinstance(menu, dict) else None
            if menu_items:
                pretty = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
            stack = data["crash"].get("stack") if isinstance(data.get("crash"), dict) else None
            for entries in (data.get("header"), data.get("events"), menu_items,
                            data.get("anr_frames"), stack, data.get("exits")):
                while isinstance(entries, list) and entries and len(pretty) > 6000:
                    entries.pop()
                    pretty = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
            if len(pretty) > 6000:
                pretty = json.dumps({"truncated": True}, indent=2)
        marker = f"{self.marker}{digest} -->"
        fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", pretty)), default=0))
        body = f"{marker}\n{fence}json\n{pretty}\n{fence}"
        repo = f"repos/{DIAGNOSTICS_REPO}"
        try:
            number = self.issue_number
            if number is None:
                issues = self.issues(DIAGNOSTICS_REPO) if open_issues is None else open_issues
                number = next((issue["number"] for issue in issues
                               if issue.get("title") == DIAGNOSTICS_TITLE), None)
            if number is None:
                number = self.api(["api", "-X", "POST", f"{repo}/issues",
                                   "-f", f"title={DIAGNOSTICS_TITLE}"])["number"]
            endpoint = f"{repo}/issues/{number}/comments"
            pages = self.api(["api", "--paginate", "--slurp", "-X", "GET",
                              endpoint, "-F", "per_page=100"])
            comment = next((item for page in pages for item in page
                            if (item.get("body") or "").startswith(self.marker)), None)
            if comment is None:
                self.api(["api", "-X", "POST", endpoint, "-f", f"body={body}"])
            elif not comment["body"].startswith(marker + "\n"):
                self.api(["api", "-X", "PATCH", f"{repo}/issues/comments/{comment['id']}",
                          "-f", f"body={body}"])
            self.last_digest = digest
        except (BridgeError, OSError, subprocess.SubprocessError, KeyError, TypeError) as exc:
            print(f"{stamp()} Diagnostics publish warning: {public_error(exc)}", file=sys.stderr)


class CrashPublisher(DiagnosticsPublisher):
    filename = "folder-agent-crash.json"
    marker = "<!-- folder-agent-crash:"
    issue_number = 116
    filter_report = staticmethod(public_crash_report)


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
                   issue_title: str, *, queue_repo: str = "", target: str = "",
                   pinned_head: str = "", ready: bool = False,
                   paths: list[str] | None = None) -> tuple[str, str]:
    root = Path(git_output(repo_path, "rev-parse", "--show-toplevel")).resolve()
    repo_slug = repo_slug_from_remote(root)
    if target and (root != repo_path.resolve() or repo_slug != target):
        raise BridgeError("Patch checkout does not match TARGET.")
    if target == SMOKE_TARGET and ready:
        raise BridgeError("Smoke test pull requests must remain drafts.")
    base = run_gh(["api", f"repos/{repo_slug}", "--jq", ".default_branch"])
    branch = f"deepseek/{issue_number}" if target else f"codex/issue-{issue_number}"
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
    if pinned_head and git_output(root, "rev-parse", "HEAD") != pinned_head:
        raise BridgeError("Target checkout changed since the prompt was prepared.")
    push_config = ("-c", "credential.helper=", "-c",
                   "credential.helper=!gh auth git-credential") if target == SMOKE_TARGET else ()
    remote_branch = publish_step("Check remote review branch", git_output, root,
                                 *push_config, "ls-remote", "--heads", "origin", branch)
    if remote_branch:
        raise BridgeError(f"Remote branch {branch} already exists but has no visible pull request.")

    patch_tool = Path(__file__).with_name("patch_apply.py")
    if not patch_tool.is_file():
        raise BridgeError(f"Patch tool is missing: {patch_tool}")
    applied = subprocess.run(
        [sys.executable, str(patch_tool), "--repo", str(root), "--response", str(response_path),
         "--apply", "--branch", branch, *(["--files", ",".join(paths)] if paths else [])],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if applied.returncode:
        diagnostics = tuple(
            line.removeprefix("Git diagnostic: ") for line in applied.stderr.splitlines()
            if line.startswith("Git diagnostic: ")
        )[:15]
        raise PublishError("Validate or apply the saved patch", diagnostics)

    changed = git_output(root, "status", "--porcelain")
    if target == SMOKE_TARGET and changed != f"?? {SMOKE_PROOF}":
        raise BridgeError("Smoke test patch may only add the synthetic proof file.")
    if not changed:
        raise BridgeError("Patch produced no changes.")
    publish_step("Stage patch files", git_output, root, "add", "--all")
    title_without_prefix = issue_title
    for prefix in CODE_TITLE_PREFIXES:
        if issue_title.startswith(prefix):
            title_without_prefix = issue_title[len(prefix):]
            break
    clean_title = re.sub(r"[^A-Za-z0-9 ._:-]", "", title_without_prefix).strip()[:64] or f"issue {issue_number}"
    author_name = "Phone Bridge Smoke Test" if target == SMOKE_TARGET else "Phone Bridge"
    author_email = "phone-bridge-smoke@example.invalid" if target == SMOKE_TARGET else "phone-bridge@users.noreply.github.com"
    author = ("-c", "user.name=" + author_name, "-c", "user.email=" + author_email)
    publish_step("Commit patch", git_output, root, *author, "commit", "-m",
                 f"Chatbot proposal: {clean_title}")
    publish_step("Push review branch", git_output, root, *push_config,
                 "push", "--set-upstream", "origin", branch)

    pr_title = (clean_title if ready else f"[Draft] {clean_title}")[:120]
    queue_link = f"https://github.com/{queue_repo}/issues/{issue_number}" if queue_repo else f"#{issue_number}"
    pr_body = (
        f"Proposed code patch from phone bridge issue {queue_link}.\n\n"
        "The patch was applied on an isolated branch after validation. "
        "No chatbot-provided commands were executed and no tests were run. "
        "Review the diff before merging."
    )
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as f:
        f.write(pr_body)
        body_file = Path(f.name)
    try:
        pr_url = publish_step("Open pull request", run_gh, [
            "pr", "create", "--repo", repo_slug, *([] if ready else ["--draft"]), "--base", base,
            "--head", branch, "--title", pr_title, "--body-file", str(body_file),
        ])
    finally:
        body_file.unlink(missing_ok=True)
    if not pr_url.startswith("https://github.com/"):
        raise BridgeError("Pull request command returned no GitHub URL.")
    git_output(root, "switch", base)
    return pr_url, repo_slug


def resume_interrupted_code_pr(repo_path: Path, response_path: Path, issue_number: int,
                               issue_title: str, *, queue_repo: str,
                               route: dict[str, Any]) -> tuple[str, str]:
    """Resume only a verified, already-committed patch; never reapply it.

    Inputs: the routed checkout, saved response, issue metadata, queue repository,
    and the persisted route including the pinned base commit.
    Outputs: the existing or newly created GitHub pull-request URL and target repo.
    Errors: BridgeError when the branch, patch, origin, base, or saved state cannot
    be proven to match; PublishError when a GitHub publication step fails.
    """
    target = route.get("target")
    pinned_head = route.get("head")
    if not isinstance(target, str) or target not in {
        f"{TARGET_OWNER}/{name}" for name in TARGET_NAMES
    }:
        raise BridgeError("Recovery held: the saved target is not an approved routed repository.")
    if not isinstance(pinned_head, str) or not re.fullmatch(r"[0-9a-f]{40}", pinned_head):
        raise BridgeError("Recovery held: the saved base commit is missing or invalid.")
    root = Path(git_output(repo_path, "rev-parse", "--show-toplevel")).resolve()
    if root != repo_path.resolve() or repo_slug_from_remote(root) != target:
        raise BridgeError("Recovery held: checkout origin does not match the saved target.")
    branch = f"deepseek/{issue_number}"
    if git_output(root, "branch", "--show-current") != branch:
        raise BridgeError("Recovery held: checkout is not on the issue's dedicated branch.")
    if git_output(root, "status", "--porcelain"):
        raise BridgeError("Recovery held: the interrupted branch has uncommitted changes.")
    head = git_output(root, "rev-parse", "HEAD")
    if head == pinned_head:
        raise BridgeError("Recovery held: no commit exists to resume.")
    parents = git_output(root, "rev-list", "--parents", "-n", "1", head).split()
    if len(parents) != 2 or parents[1] != pinned_head:
        raise BridgeError("Recovery held: branch is not exactly one commit on the saved base.")
    changed = git_output(root, "diff", "--name-only", pinned_head, head).splitlines()
    allowed_paths = route.get("paths")
    if not isinstance(allowed_paths, list) or not changed or not set(changed).issubset(set(allowed_paths)):
        raise BridgeError("Recovery held: the commit changes paths outside the saved request.")

    try:
        from patch_apply import APPLY_OPTIONS, load_patch

        patch, _ = load_patch(response_path, root, pinned_head, allowed_paths)
    except (ImportError, OSError, UnicodeError, ValueError) as exc:
        raise BridgeError("Recovery held: the saved patch cannot be verified.") from exc
    with tempfile.TemporaryDirectory(prefix="phone-bridge-recovery-") as directory:
        expected_repo = Path(directory) / "expected"
        publish_step("Prepare recovery proof", git_output, Path(directory),
                     "clone", "--local", "--no-hardlinks", "--no-checkout",
                     "--", str(root), str(expected_repo))
        publish_step("Load pinned recovery base", git_output, expected_repo,
                     "switch", "--detach", pinned_head)
        checked = subprocess.run(
            ["git", "-C", str(expected_repo), "apply", "--check", *APPLY_OPTIONS, "-"],
            input=patch, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if checked.returncode:
            raise BridgeError("Recovery held: saved patch no longer applies to its pinned base.")
        applied = subprocess.run(
            ["git", "-C", str(expected_repo), "apply", *APPLY_OPTIONS, "-"],
            input=patch, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if applied.returncode:
            raise BridgeError("Recovery held: saved patch could not be applied in the proof copy.")
        publish_step("Stage recovery proof", git_output, expected_repo, "add", "--all")
        expected_tree = publish_step("Verify expected patch tree", git_output,
                                     expected_repo, "write-tree")
    actual_tree = git_output(root, "rev-parse", head + "^{tree}")
    if actual_tree != expected_tree:
        raise BridgeError("Recovery held: saved commit does not exactly match the saved patch.")

    base = run_gh(["api", f"repos/{target}", "--jq", ".default_branch"])
    remote_base = publish_step("Verify remote base", git_output, root, "ls-remote", "origin",
                               f"refs/heads/{base}").split()
    if not remote_base or remote_base[0] != pinned_head:
        raise BridgeError("Recovery held: target main changed since this job was prepared.")
    remote_branch = publish_step("Inspect recovery branch", git_output, root, "ls-remote",
                                 "--heads", "origin", branch).split()
    if remote_branch and remote_branch[0] != head:
        raise BridgeError("Recovery held: a different commit already owns the remote branch.")
    existing = run_gh(
        ["pr", "view", branch, "--repo", target, "--json", "url", "--jq", ".url"],
        check=False,
    )
    if existing.startswith("https://github.com/"):
        return existing, target
    if not remote_branch:
        publish_step("Publish recovered branch", git_output, root, "push", "--set-upstream",
                     "origin", branch)

    title_without_prefix = issue_title
    for prefix in CODE_TITLE_PREFIXES:
        if issue_title.startswith(prefix):
            title_without_prefix = issue_title[len(prefix):]
            break
    clean_title = re.sub(r"[^A-Za-z0-9 ._:-]", "", title_without_prefix).strip()[:64] or f"issue {issue_number}"
    queue_link = f"https://github.com/{queue_repo}/issues/{issue_number}"
    pr_body = (
        f"Recovered validated code patch from phone bridge issue {queue_link}.\n\n"
        "The saved commit was verified against the original patch and pinned base. "
        "No chatbot-provided commands were executed and no tests were run. "
        "Review the diff and rely on repository checks before merging."
    )
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as file:
        file.write(pr_body)
        body_file = Path(file.name)
    try:
        pr_url = publish_step("Open recovered pull request", run_gh, [
            "pr", "create", "--repo", target, "--draft", "--base", base,
            "--head", branch, "--title", f"[Draft] {clean_title}"[:120],
            "--body-file", str(body_file),
        ])
    finally:
        body_file.unlink(missing_ok=True)
    if not pr_url.startswith("https://github.com/"):
        raise PublishError("Open recovered pull request")
    return pr_url, target


def comment_code_and_close(repo: str, issue_number: int, pr_url: str, state: dict[str, Any],
                           state_path: Path, input_name: str) -> None:
    digest = hashlib.sha256(pr_url.encode("utf-8")).hexdigest()[:16]
    marker = f"<!-- deepseek-phone-bridge-code-result:{issue_number}:{digest} -->"
    if not existing_result_marker(repo, issue_number, marker):
        body = (
            f"Validated code patch applied on a separate branch. PR for review: {pr_url}\n\n"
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
    print(f"Issue #{issue_number}: code PR created and issue marked complete: {pr_url}")


def process_issue(issue: dict[str, Any], repo: str, owner: str, input_dir: Path,
                  output_dir: Path, code_repo: Path | None,
                  state: dict[str, Any], state_path: Path, checkouts: Path | None = None) -> None:
    number = issue.get("number")
    title = issue.get("title") or ""
    author = (issue.get("author") or {}).get("login") or ""
    code_mode = title.startswith(CODE_TITLE_PREFIXES)
    text_mode = title.startswith(TEXT_TITLE_PREFIXES)
    generic_job = title.startswith((GENERIC_TEXT_TITLE_PREFIX.rstrip(),
                                    GENERIC_CODE_TITLE_PREFIX.rstrip()))
    generic_code = title.startswith(GENERIC_CODE_TITLE_PREFIX.rstrip())
    if not isinstance(number, int):
        return
    if not (text_mode or code_mode):
        return
    if not issue_author_has_write_access(repo, author, owner):
        print(f"Issue #{number}: refused; author lacks write access to the bridge queue.")
        return
    # Qwen code requests use the same managed checkouts as DeepSeek (9 Dec 2026).
    routed = title.startswith(("[DeepSeek-Code]", "[Qwen-Code]")) or generic_code
    if code_mode and not routed and code_repo is None:
        print(f"Issue #{number}: code mode needs --code-repo; no prompt was dispatched.")
        return
    body = strip_claude_footer(issue.get("body") or "")
    generic_data = None
    if generic_job:
        try:
            generic_data = parse_generic_job(title, body)
        except ProtocolError as exc:
            if generic_code or str(exc) == DEEPSEEK_LEGAL_BLOCK:
                report_code_state(repo, number, "invalid-job", f"Rejected job: {exc}")
            else:
                print(f"Issue #{number}: rejected generic job: {exc}")
            return
        prompt = generic_data["prompt"]
    else:
        prompt = parse_prompt(body)
        if prompt is None:
            print(f"Issue #{number}: ignored; missing {PROTOCOL} / PROMPT header.")
            return

    key = str(number)
    current = state["jobs"].get(key, {})
    if current.get("status") == "complete":
        return
    provider = (generic_data["provider"] if generic_data is not None else
                "Claude" if title.startswith(("[Claude]", "[Claude-Code]")) else
                "Qwen" if title.startswith(("[Qwen]", "[Qwen-Code]")) else "DeepSeek")
    try:
        validate_provider_content(provider, title, body)
    except ProtocolError as exc:
        report_code_state(repo, number, "blocked-content", str(exc))
        return
    input_name = make_input_name(number)
    if provider == "DeepSeek" and time.time() < DEEPSEEK_RESUME_AT and not current.get("output"):
        return
    route = {}
    if routed:
        try:
            if generic_data is not None:
                target, paths, ready = (
                    generic_data["target"], generic_data["files"], generic_data["ready"]
                )
            else:
                target, paths, ready = code_headers(body)
            if target is None:
                report_code_state(repo, number, "invalid-target", "No valid TARGET line")
                return
            if provider == "DeepSeek" and target in {f"{TARGET_OWNER}/Opencode-", f"{TARGET_OWNER}/uclrcde"}:
                report_code_state(repo, number, "blocked-content", DEEPSEEK_LEGAL_BLOCK)
                return
            if current.get("route"):
                route = current["route"]
                # Pinned requests saved by older bridge versions may still include the footer.
                saved_request = route["request"]
                if ((target, paths, ready) != (route["target"], route["paths"], route["ready"])
                        or prompt not in (saved_request, strip_claude_footer(saved_request).rstrip())):
                    raise BridgeError("Issue body changed after pickup; submit a new issue.")
                code_repo = Path(route["checkout"])
            else:
                code_repo, head = prepare_target(
                    checkouts or Path.home() / ".phone-bridge-checkouts", target, repo
                )
                route = {"target": target, "paths": paths, "ready": ready, "request": prompt,
                         "checkout": str(code_repo.resolve()), "head": head,
                         "context": file_context(code_repo, head, paths)}
                state["jobs"][key] = {**current, "route": route}
                atomic_json(state_path, state)
            report_code_state(repo, number, "picked-up", f"Picked up for {target}.")
            prompt += "\n\nTarget repository: " + target + "\nFILES from the pinned checkout (JSON):\n" + route["context"]
        except (BridgeError, OSError, ValueError, subprocess.CalledProcessError) as exc:
            detail = str(exc) if isinstance(exc, BridgeError) and str(exc).startswith(("FILES ", "Provide one ", "Issue body ", "Target checkout ", "Checkout origin ")) else "Check the target checkout and GitHub connection."
            report_code_state(repo, number, "failed", f"Failed to prepare job: {detail}")
            return
    # Requests already on the phone keep the format they were placed with (see handoff below).
    whole_files = bool(code_mode and provider in WHOLE_FILE_PROVIDERS and current.get(
        "whole_files", not (current.get("input") or current.get("output"))))
    if code_mode:
        # Edit blocks, not diffs (9 Dec 2026): bridge #73's diff was rejected by git. The phone app
        # saves this kind of reply as plain text, and patch_apply.py turns the blocks into a diff.
        prompt = prompt.rstrip() + "\n\n" + (WHOLE_FILE_INSTRUCTIONS if whole_files else EDIT_BLOCK_INSTRUCTIONS)
    reask = current.get("reask_note") if code_mode else None
    # Handoffs already on the phone keep the wording they were placed with: rewording one would
    # make it a new request and send it again.
    handoff = provider in HANDOFF_SCRIPT_PROVIDERS and current.get(
        "handoff_script", not (current.get("input") or current.get("output")))
    if handoff:
        prompt = handoff_script(title, prompt, reask)
    elif reask:
        prompt += "\n\n" + reask
    try:
        validate_provider_content(provider, prompt)
    except ProtocolError as exc:
        report_code_state(repo, number, "blocked-content", str(exc))
        return
    prompt = f"PHONE-CHAT-PROVIDER: {provider}\n\n" + prompt
    expected = prompt.rstrip() + "\n"
    input_path = input_dir / input_name
    response_path = output_dir / output_name(input_name, expected)
    existing = input_path.read_text(encoding="utf-8", errors="replace") if input_path.exists() else None
    if existing is not None and existing != expected:
        ours = (current.get("input") == input_name and current.get("prompt_sha256")
                == hashlib.sha256(existing.rstrip("\n").encode("utf-8")).hexdigest())
        if not ours:
            print(f"Issue #{number}: local input name conflict; leaving it untouched.")
            return
    if existing != expected and response_path.is_file():
        if existing is not None:
            input_path.unlink()
    elif existing != expected:
        too_long = provider_length_error(provider, expected)
        if too_long:
            report_code_state(repo, number, "too-long", too_long)
            return
        now = time.time()
        if provider == "DeepSeek" and now < DEEPSEEK_RESUME_AT:
            return
        pacing, handoffs, clock = chat_pacing(input_dir, state, provider, now)
        if pacing["paused"]:
            return
        if pacing["next_at"] > now:
            report_pacing_wait(repo, number, provider, state, state_path, clock)
            return
        # One in flight per chatbot, across every sender (17 Dec 2026).
        if not take_lease(input_dir, provider, number, now):
            return
        # Persist the reservation before making the file visible to the phone.
        state.setdefault("handoff_history", {})[provider] = [t for t in handoffs if t > now - 172800] + [now]
        atomic_json(state_path, state)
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
        "placed_at": current.get("placed_at") or round(time.time(), 1),
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "output": response_path.name,
        **({"apply_attempt": current["apply_attempt"]}
           if current.get("output") == response_path.name and "apply_attempt" in current else {}),
        **({"publish_result": current["publish_result"]}
           if current.get("output") == response_path.name and "publish_result" in current else {}),
        **({"route": route} if routed else {}),
        **({"handoff_script": True} if handoff else {}),
        **({"whole_files": True} if whole_files else {}),
        **({"received": current["received"]}
           if current.get("output") == response_path.name and "received" in current else {}),
        **({key_name: current[key_name] for key_name in ("reasks", "reask_note", "pacing_notified", "format_retry")
            if key_name in current}),
    }
    atomic_json(state_path, state)
    sent_path = output_dir / response_path.name.replace(".response.txt", ".sent")
    if routed and (sent_path.is_file() or response_path.is_file()):
        report_code_state(repo, number, "sent", f"Sent to {provider}.")
    if not response_path.is_file():
        # The phone app writes <name>_<hash8>.failed after its automatic retries run out,
        # so the reason shows up on the issue instead of only on the phone's screen.
        failed_path = output_dir / response_path.name.replace(".response.txt", ".failed")
        if failed_path.is_file():
            reason = failed_path.read_text(encoding="utf-8", errors="replace").strip()[:500]
            report_code_state(repo, number, "phone-failed",
                              f"The phone app could not send this request: {reason or 'no reason given'}")
        return
    if code_mode:
        job = state["jobs"][key]
        if "publish_result" in job:
            pr_url, target_repo = job["publish_result"]
            if routed:
                report_code_state(repo, number, "applied", f"Diff applied in {target_repo}.")
            comment_code_and_close(repo, number, pr_url, state, state_path, input_name)
            return
        if (str(job.get("apply_attempt", "")).startswith(APPLY_STAGE) and routed and route
                and route.get("target") != SMOKE_TARGET):
            # 17 Dec 2026: a held reply that the bridge can read now (whole files) is applied once,
            # so Micah doesn't paste the same Qwen job again. retry_saved_reply clears apply_attempt.
            retry_saved_reply(repo, number, job, state, state_path, output_dir, response_path,
                              code_repo, route)
        if "apply_attempt" in job:
            if str(job["apply_attempt"]).startswith(APPLY_STAGE):
                # Nothing was committed, so there is nothing to recover: send it back, or hold it.
                if not reask_after_rejected_reply(repo, number, job, state, state_path, input_dir,
                                                  response_path, code_repo, job["apply_attempt"]):
                    report_code_state(repo, number, "failed", failure_text(job))
                return
            if routed and route and route.get("target") != SMOKE_TARGET:
                try:
                    pr_url, target_repo = resume_interrupted_code_pr(
                        code_repo, response_path, number, title,
                        queue_repo=repo, route=route,
                    )
                except (BridgeError, OSError, subprocess.SubprocessError) as exc:
                    reason = str(exc) if isinstance(exc, BridgeError) else "Recovery check could not finish safely."
                    job["recovery_attempt"] = {"status": "held", "reason": reason}
                    atomic_json(state_path, state)
                    report_code_state(repo, number, "failed", reason)
                    print(f"Issue #{number}: recovery held; {reason}")
                    return
                job.pop("apply_attempt", None)
                job["publish_result"] = [pr_url, target_repo]
                job.pop("recovery_attempt", None)
                atomic_json(state_path, state)
                report_code_state(repo, number, "applied", f"Recovered commit in {target_repo}.")
                comment_code_and_close(repo, number, pr_url, state, state_path, input_name)
                return
            report_code_state(repo, number, "failed", job["apply_attempt"])
            return
        job["apply_attempt"] = "A saved-reply apply attempt was interrupted. Held for review."
        atomic_json(state_path, state)
        try:
            assert code_repo is not None
            if route.get("target") == SMOKE_TARGET:
                pr_url, target_repo = publish_smoke_reply(
                    code_repo, response_path, number, title, repo, route["head"],
                )
            else:
                pr_url, target_repo = create_code_pr(
                    code_repo, response_path, number, title, queue_repo=repo,
                    target=route.get("target", ""), pinned_head=route.get("head", ""),
                    ready=route.get("ready", False), paths=route.get("paths") or None,
                )
        except (BridgeError, OSError) as exc:
            stage = str(exc) if isinstance(exc, PublishError) else "Check target checkout or branch state"
            message = f"{stage} failed. Saved reply held for recovery."
            if isinstance(exc, PublishError) and exc.diagnostics:
                message += "\n\n" + "\n".join(exc.diagnostics)
            job["apply_attempt"] = message
            if isinstance(exc, PublishError) and str(exc) == APPLY_STAGE:
                job["received"] = received_note(response_path)
            atomic_json(state_path, state)
            if (isinstance(exc, PublishError) and str(exc) == APPLY_STAGE
                    and reask_after_rejected_reply(repo, number, job, state, state_path, input_dir,
                                                   response_path, code_repo, message)):
                return
            report_code_state(repo, number, "failed", failure_text(job))
            return
        job["publish_result"] = [pr_url, target_repo]
        atomic_json(state_path, state)
        if routed:
            report_code_state(repo, number, "applied", f"Diff applied in {target_repo}.")
        comment_code_and_close(repo, number, pr_url, state, state_path, input_name)
    else:
        comment_and_close(repo, number, prompt, input_name, response_path, state, state_path)

def reask_after_rejected_reply(repo: str, number: int, job: dict, state: dict, state_path: Path,
                               input_dir: Path, response_path: Path, code_repo: Path | None,
                               reason: str) -> bool:
    """Send a code reply that could not be applied back to the chatbot, with the reason.

    Only when nothing was committed: the checkout is clean and still on its default branch.
    Returns True when the request was sent again; False when the job must stay held.
    """
    reasks = int(job.get("reasks", 0))
    if reasks >= MAX_REASKS or code_repo is None:
        return False
    try:
        root = Path(git_output(code_repo, "rev-parse", "--show-toplevel")).resolve()
        base = run_gh(["api", f"repos/{repo_slug_from_remote(root)}", "--jq", ".default_branch"])
        if git_output(root, "branch", "--show-current") != base or git_output(root, "status", "--porcelain"):
            return False
    except (BridgeError, OSError, subprocess.SubprocessError):
        return False
    rejected = response_path.with_name(response_path.name.replace(".response.txt", f".rejected{reasks + 1}.txt"))
    try:
        response_path.replace(rejected)
    except OSError:
        return False
    input_name = job.get("input")
    if input_name:
        (input_dir / input_name).unlink(missing_ok=True)
    drop_lease(input_dir, job.get("provider", "DeepSeek"), number)
    job["reasks"] = reasks + 1
    job["reask_note"] = (
        f"YOUR PREVIOUS REPLY COULD NOT BE APPLIED (try {reasks + 2} of {MAX_REASKS + 1}): "
        f"{reason.strip()[:600]}\n"
        + ("Reply again with every file in full, each in its own code block under its own FILE: line."
           if job.get("whole_files") else
           "Copy every SEARCH part exactly from the FILES content above, then reply again with the full set of edit blocks.")
    )
    job.pop("apply_attempt", None)
    job.pop("recovery_attempt", None)
    job["status"] = "reasked"
    atomic_json(state_path, state)
    received = job.pop("received", "")
    report_code_state(repo, number, f"reasked-{reasks + 1}",
                      f"The reply could not be applied, so it was sent back to the chatbot with the reason "
                      f"(try {reasks + 2} of {MAX_REASKS + 1}): {reason.strip()[:300]}"
                      + (f"\n\n{received}" if received else ""))
    atomic_json(state_path, state)
    return True


def received_note(response_path: Path) -> str:
    """Describe a saved reply that could not be applied, for the bridge issue (never the chatbot).

    Inputs: the saved reply. Outputs: patch_apply.describe_reply's note, or "" when it can't be
    read. Errors: none.
    """
    try:
        from patch_apply import describe_reply
        return describe_reply(response_path.read_text(encoding="utf-8", errors="replace"))
    except (ImportError, OSError):
        return ""


def failure_text(job: dict) -> str:
    """The failure message for the issue: the stage, then what the reply held when known."""
    received = job.get("received")
    return str(job.get("apply_attempt", "")) + (f"\n\n{received}" if received else "")


def saved_replies(output_dir: Path, response_path: Path, input_name: str | None) -> list[Path]:
    """The held reply first, then the earlier rejected replies to the same job, newest first."""
    replies = [response_path] if response_path.is_file() else []
    if input_name:
        base = re.sub(r"(?i)\.txt$", "", input_name)
        numbered = []
        for path in output_dir.glob(glob.escape(base) + "_*.rejected*.txt"):
            match = re.search(r"\.rejected(\d+)\.txt$", path.name)
            if match:
                numbered.append((int(match.group(1)), path))
        replies += [path for _number, path in sorted(numbered, reverse=True)]
    return replies


def retry_saved_reply(repo: str, number: int, job: dict, state: dict, state_path: Path,
                      output_dir: Path, response_path: Path, code_repo: Path | None,
                      route: dict[str, Any]) -> bool:
    """Apply a held code reply once more when the bridge can now read it as whole files.

    Inputs: the job, its saved replies and its pinned route. Once per job, the held reply and the
    earlier rejected ones are read again; the newest that gives whole files for the job's FILES is
    put back as the reply to apply. Outputs: True when apply_attempt was cleared so the caller
    applies it now; False when nothing changed. When none can be read, the issue gets a note of
    what the held reply was, once. Errors: none; git problems leave the job held.
    """
    if job.get("format_retry") or code_repo is None:
        return False
    paths, head = route.get("paths"), route.get("head")
    if not isinstance(paths, list) or not paths or not isinstance(head, str):
        return False
    try:
        from patch_apply import PatchError, load_patch, reply_format
    except ImportError:
        return False
    chosen = None
    for candidate in saved_replies(output_dir, response_path, job.get("input")):
        try:
            text = candidate.read_text(encoding="utf-8")
            if reply_format(text, paths) != "whole files":
                continue
            load_patch(candidate, Path(code_repo), head, paths)
        except (PatchError, OSError, UnicodeError, BridgeError):
            continue
        chosen = candidate
        break
    if chosen is None:
        job["format_retry"] = True
        if response_path.is_file() and not job.get("received"):
            job["received"] = received_note(response_path)
        atomic_json(state_path, state)
        return False
    try:
        root = Path(git_output(Path(code_repo), "rev-parse", "--show-toplevel")).resolve()
        base = run_gh(["api", f"repos/{repo_slug_from_remote(root)}", "--jq", ".default_branch"])
        if git_output(root, "branch", "--show-current") != base or git_output(root, "status", "--porcelain"):
            return False
        if git_output(root, "rev-parse", "HEAD") != head:
            # Another job pulled newer commits into this clean, bridge-managed checkout. Go back to
            # the pinned base the reply was written against; the next pickup pulls again.
            git_output(root, "merge-base", "--is-ancestor", head, "HEAD")
            git_output(root, "reset", "--keep", head)
        if chosen != response_path:
            if response_path.is_file():
                taken = {p.name for p in output_dir.iterdir()}
                spare = 1
                while response_path.name.replace(".response.txt", f".rejected{spare}.txt") in taken:
                    spare += 1
                response_path.replace(response_path.with_name(
                    response_path.name.replace(".response.txt", f".rejected{spare}.txt")))
            shutil.copyfile(chosen, response_path)
    except (BridgeError, OSError, subprocess.SubprocessError):
        return False
    job["format_retry"] = True
    job.pop("apply_attempt", None)
    job.pop("received", None)
    atomic_json(state_path, state)
    which = "the last reply" if chosen == response_path else "an earlier reply to the same job"
    report_code_state(repo, number, "retry-saved",
                      f"Trying {which} again: it gives whole files, which the bridge can apply now.")
    return True


def refuse_stale_build(repo, number, error):
    try:
        report_code_state(repo, number, "apk-stale-worker", str(error))
    except (BridgeError, OSError, subprocess.SubprocessError) as exc:
        print(f"Issue #{number}: could not post build refusal: {exc}", file=sys.stderr)


FACTORY_WAIT_TEXT = {
    "pending": "Waiting for the factory: {head} is still being built and tested in the "
               "pinned container. The phone builds it once that run is green.",
    "missing": "Waiting for the factory: {head} has no factory result yet. The phone only "
               "builds commits the factory has already built and tested green.",
    "failure": "Not building {head}: the factory found a failure on this commit. The "
               "factory repairs it on a new commit; request that commit instead.",
    "error": "Not building {head}: the factory run on this commit hit a setup or network "
             "problem. It retries by itself; this request is checked again on the next poll.",
}


def factory_verdict(approved_head):
    """Ask GitHub for the factory's verdict on one commit.

    Inputs: approved_head, the full commit the worker is about to build.
    Outputs: "success", "failure", "error", "pending" or "missing"; "missing" also
        when GitHub cannot be reached, so an unreachable check never builds.
    Errors: none raised.
    """
    try:
        raw = run_gh(["api", f"repos/{BRIDGE_REPO}/commits/{approved_head}/status"], timeout=60)
        return factory_state(json.loads(raw).get("statuses"))
    except (BridgeError, OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return "missing"


def process_apk_issue(issue, repo, owner, state, state_path, source, approved_head, update_folder=None):
    number = issue.get("number")
    if type(number) is not int or number < 1:
        return
    if (issue.get("author") or {}).get("login", "").casefold() != owner.casefold():
        return
    requested = requested_commit(issue.get("body"))
    if requested is None:
        report_code_state(repo, number, "apk-invalid",
                          "Build request refused: unexpected body. Expected "
                          "PHONE-BRIDGE-BUILD-APK/2 commit=<full commit>.")
        return
    if approved_head is None:
        return
    if requested != approved_head:
        # Another worker may be the right one, so only say why this one won't build.
        report_code_state(repo, number, "apk-wrong-commit",
                          f"Build request not taken by this worker: it asks for {requested[:10]}, "
                          f"but this worker runs {approved_head[:10]}.")
        return
    key = str(number)
    prior = state["jobs"].get(key, {})
    if prior.get("kind") == "apk":
        if prior.get("status") == "running":
            prior.update(status="interrupted", result="Build interrupted. Check Downloads and the local log before requesting a new build.")
            atomic_json(state_path, state)
        report_code_state(repo, number, "apk-result", prior["result"])
        return
    try:
        require_current_head(source, approved_head)
        verdict = factory_verdict(approved_head)
        if verdict != "success":
            # Leave the request open: a pending or missing verdict is checked again on
            # the next poll; a red one is being repaired by the factory on a new commit.
            report_code_state(repo, number, f"apk-factory-{verdict}", FACTORY_WAIT_TEXT.get(
                verdict, FACTORY_WAIT_TEXT["missing"]).format(head=approved_head[:10]))
            return
        report_code_state(repo, number, "apk-start", f"Building APK from locally approved revision {approved_head}.")
        state["jobs"][key] = {"kind": "apk", "status": "running"}
        atomic_json(state_path, state)
    except StaleWorkerError as exc:
        refuse_stale_build(repo, number, exc)
        raise
    try:
        result = build_apk(source, approved_head, number, state_path.parent,
                           Path.home() / "storage/downloads")
        status = "complete"
    except StaleWorkerError as exc:
        try:
            state["jobs"].pop(key)
            atomic_json(state_path, state)
        except OSError as cleanup_error:
            print(f"Issue #{number}: could not clear build state: {cleanup_error}", file=sys.stderr)
        refuse_stale_build(repo, number, exc)
        raise
    except (ApkBuildError, OSError) as exc:
        status = "failed"
        detail = str(exc) if isinstance(exc, ApkBuildError) else "Local file operation failed."
        result = f"APK build failed: {detail} Local log, if created: apk-build-{number}.log."
    if status == "complete":
        result += publish_apk_release(repo, number, approved_head)
        if update_folder is not None:
            apk = Path.home() / "storage/downloads" / f"ChatbotFolderAgent-{approved_head[:10]}-issue-{number}.apk"
            result += stage_update(update_folder, apk, number, approved_head, source)
    state["jobs"][key].update(status=status, result=result)
    atomic_json(state_path, state)
    report_code_state(repo, number, "apk-result", result)
    if status == "complete":
        # A finished build request left open blocks the next one (seen 3-4 Dec), so close it.
        try:
            run_gh(["issue", "close", str(number), "--repo", repo, "--reason", "completed"])
        except (BridgeError, OSError, subprocess.SubprocessError):
            print(f"Issue #{number}: build finished but the issue could not be closed.")


def gradle_version(source: Path, approved_head: str) -> tuple[int, str]:
    """versionCode and versionName of the app at the approved revision."""
    text = subprocess.run(["git", "-C", str(source), "show", f"{approved_head}:phone-agent/app/build.gradle"],
                          capture_output=True, text=True, check=True, timeout=30).stdout
    code = re.search(r"versionCode\s+(\d+)", text)
    name = re.search(r"versionName\s+['\"]([^'\"]+)['\"]", text)
    if not code or not name:
        raise ValueError("versionCode/versionName not found in build.gradle")
    return int(code.group(1)), name.group(1)


def stage_update(folder: Path, apk: Path, number: int, approved_head: str, source: Path) -> str:
    """Put the built APK and a small note in the shared folder for the app's Install update button.

    Returns a line for the build result. A failure here never fails the build.
    """
    try:
        code, name = gradle_version(source, approved_head)
        digest = hashlib.sha256(apk.read_bytes()).hexdigest()
        target = f"{UPDATE_PREFIX}{approved_head[:10]}-{number}.apk"
        fd, staging = tempfile.mkstemp(prefix=".bridge-update-", dir=folder)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(apk.read_bytes())
            os.replace(staging, folder / target)
        except BaseException:
            Path(staging).unlink(missing_ok=True)
            raise
        for old in folder.glob(f"{UPDATE_PREFIX}*.apk"):
            if old.name != target:
                old.unlink(missing_ok=True)
        atomic_json(folder / UPDATE_INFO, {"schema": 1, "version_code": code, "version_name": name,
                                           "file": target, "sha256": digest,
                                           "built_from": approved_head[:10], "build": number})
        return f"\nIn-app update: version {name} ({code}) is ready; the Folder Agent shows an Install update button."
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return f"\nIn-app update: not staged ({public_error(exc)})."


def publish_apk_release(repo: str, number: int, approved_head: str) -> str:
    """Attach the built APK to a release in the private bridge repo, so Obtainium can install it.

    Returns a line to append to the build result. A failure here never fails the build.
    """
    filename = f"ChatbotFolderAgent-{approved_head[:10]}-issue-{number}.apk"
    apk = Path.home() / "storage/downloads" / filename
    tag = f"apk-{approved_head[:10]}-{number}"
    try:
        run_gh(["release", "create", tag, str(apk), "--repo", repo,
                "--title", f"Folder Agent {approved_head[:10]} (build #{number})",
                "--notes", f"Built on the phone from {approved_head}. Install with Obtainium.",
                "--target", approved_head])
    except (BridgeError, OSError, subprocess.SubprocessError):
        return "\nRelease: not published (Downloads copy is still there)."
    return f"\nRelease: {tag} (Obtainium can install it)."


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
                        help="local clean GitHub checkout used only for [Claude-Code] issues")
    parser.add_argument("--checkouts", type=Path, default=Path.home() / ".phone-bridge-checkouts",
                        help="parent directory for automatically managed DeepSeek and Qwen target clones")
    parser.add_argument("--poll", type=int, default=POLL_SECONDS_DEFAULT)
    parser.add_argument("--enable-apk-build", action="store_true",
                        help="allow owner APK requests for the Git revision loaded at startup")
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

    leases = ExitStack()
    try:
        started_at = round(time.time(), 1)
        args.state.parent.mkdir(parents=True, exist_ok=True)
        lock_path = args.state.parent / "bridge.lock"
        lease = leases.enter_context(lock_path.open("a+"))
        # Also honor the per-state lock used by workers from earlier checkouts.
        legacy_path = args.state.with_suffix(args.state.suffix + ".lock")
        for path in dict.fromkeys((lock_path, legacy_path)):
            lock = lease if path == lock_path else leases.enter_context(path.open("a+"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                lock.seek(0)
                try:
                    pid = json.load(lock)["pid"]
                except (ValueError, KeyError, TypeError):
                    pid = "unknown"
                print(f"{stamp()} another worker is running (pid {pid})", file=sys.stderr)
                return 3
        source = Path(__file__).resolve().parent
        approved_head = verify_source(source) if args.enable_apk_build else checkout_head(source)
        pid = os.getpid()
        lease.seek(0)
        lease.truncate()
        json.dump({"pid": pid, "started_at": started_at, "approved_head": approved_head}, lease)
        lease.flush()

        identity = verify_private_repo(args.repo, args.owner)
        print(f"Authenticated as {identity}; private repo verified: {args.repo}.")
        print("Chat issues return replies; [DeepSeek-Code], [Qwen-Code] and [Claude-Code] issues apply validated diff data and open draft PRs. No chatbot commands are executed.")
        state = read_state(args.state)
        diagnostics = DiagnosticsPublisher(args.input)
        crashes = CrashPublisher(args.input)
        # Owner, 17 Dec 2026: OpenCode off; the Folder Agent builds the apccs jobs Codex hands off.
        relay = (ApccsRelay(run_gh, gh_json, args.input, args.repo, args.owner,
                            issue_author_has_write_access)
                 if args.repo.casefold() == DIAGNOSTICS_REPO else None)
        failure_streak = 0
        open_numbers: set[int] = set()
        health = {"pid": pid, "started_at": started_at,
                  "commit": approved_head[:10], "poll_seconds": args.poll,
                  "last_ok_at": 0, "failure_streak": 0, "last_error": ""}
        next_head_check = time.monotonic() + 60
        print(f"{stamp()} Bridge started; heartbeat goes to {args.input / STATUS_FILE}.")
        while True:
            delay = args.poll
            try:
                issues = list_issues(args.repo)
                open_numbers = {i["number"] for i in issues if isinstance(i.get("number"), int)}
                crashes.tick()
                diagnostics.tick(issues if args.repo.casefold() == DIAGNOSTICS_REPO else None)
                if relay is not None:
                    try:
                        relay.tick()
                    except (BridgeError, OSError, ValueError, KeyError, TypeError) as exc:
                        print(f"{stamp()} apccs relay warning: {public_error(exc)}", file=sys.stderr)
                for issue in sorted(issues, key=lambda x: x.get("number", 0)):
                    try:
                        if issue.get("title") == DIAGNOSTICS_TITLE:
                            continue
                        if (issue.get("title") or "").strip() == BUILD_TITLE:
                            process_apk_issue(issue, args.repo, args.owner, state, args.state, source,
                                              approved_head if args.enable_apk_build else None,
                                              update_folder=args.input)
                            continue
                        process_issue(issue, args.repo, args.owner, args.input, args.output,
                                      args.code_repo, state, args.state, args.checkouts.expanduser())
                    except (BridgeError, OSError, subprocess.SubprocessError) as exc:
                        print(f"{stamp()} Issue #{issue.get('number', '?')} warning: {exc}", file=sys.stderr)
                if failure_streak:
                    print(f"{stamp()} GitHub reachable again after {failure_streak} failed checks.")
                failure_streak = 0
                health.update(last_ok_at=round(time.time(), 1), failure_streak=0, last_error="")
            except (BridgeError, OSError, subprocess.SubprocessError) as exc:
                failure_streak += 1
                delay = poll_retry_delay(args.poll, failure_streak)
                health.update(failure_streak=failure_streak, last_error=public_error(exc))
                print(f"{stamp()} Poll warning: {exc}; retrying in {delay} seconds.", file=sys.stderr)
            write_status(args.input, health, state, open_numbers)
            if args.once:
                return 0
            next_poll = time.monotonic() + delay
            while next_head_check <= next_poll:
                time.sleep(max(0, next_head_check - time.monotonic()))
                require_current_head(source, approved_head)
                next_head_check = time.monotonic() + 60
            time.sleep(max(0, next_poll - time.monotonic()))
    except StaleWorkerError as exc:
        print(f"Bridge stopped: {exc}", file=sys.stderr)
        return 4
    except (BridgeError, ApkBuildError, OSError) as exc:
        print(f"Bridge stopped: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Bridge stopped by user.")
        return 130
    finally:
        leases.close()


if __name__ == "__main__":
    raise SystemExit(main())
