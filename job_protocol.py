"""Provider-neutral job envelope for GitHub Issues worker adapters.

The sender can be any authorized bot. The provider names describe the phone-side
chat destination, not the bot that created the issue.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any


PROTOCOL = "UNIVERSAL-BUILDER-JOB/1"
TEXT_TITLE_PREFIX = "[Builder-Text] "
CODE_TITLE_PREFIX = "[Builder-Code] "
ALLOWED_PROVIDERS = {"claude": "Claude", "deepseek": "DeepSeek", "qwen": "Qwen"}
TARGET_OWNER = "someonee12345678-hue"
TARGET_NAMES = {"apccs", "uclrcde", "omniguide", "corolla-obd"}
MAX_FILES = 32
SECRET_MARKERS = ("ghp_", "github_pat_", "AIza", "sk-", "-----BEGIN")


class ProtocolError(ValueError):
    """A generic job envelope is malformed or outside the allowed scope."""


DEEPSEEK_LEGAL_BLOCK = "DeepSeek cannot receive legal content, including fictional legal matters."
LEGAL_TERMS = re.compile(
    r"\b(?:legal|illegal|laws?|case[\W_]*law|court(?:room|house|s)?|lawsuits?|litigat\w*|"
    r"attorneys?|lawyers?|paralegals?|judges?|judicial|jurisprudence|statutes?|statutory|"
    r"plaintiffs?|defendants?|prosecut\w*|subpoenas?|affidavits?|indictments?|"
    r"legislation|ordinances?|jurisdiction|contracts?|torts?|arbitration|"
    r"legaltech|legalese|civil[\W_]+rights|criminal[\W_]+charges|uclrcde|canlii|tribunals?|self[\W_]*represented)\b",
    re.IGNORECASE,
)


def validate_provider_content(provider: str, *parts: str) -> None:
    """Reject known legal content before routing. The phone reviews the full DeepSeek payload."""
    if provider == "DeepSeek" and any(
        LEGAL_TERMS.search(unicodedata.normalize("NFKC", part).replace("_", " "))
        for part in parts
    ):
        raise ProtocolError(DEEPSEEK_LEGAL_BLOCK)


# Per-message size caps for the phone chat sites, in characters, with room to spare.
# DeepSeek's web chat takes about 40,000 characters a message (Sixth Tone, 16 Nov 2026).
# Qwen Chat publishes no figure, so it gets the same cap until one is known.
PROVIDER_CHAR_LIMITS = {"DeepSeek": 36_000, "Qwen": 36_000}


def provider_length_error(provider: str, text: str) -> str | None:
    """Return a stop message when text is over the provider's per-message cap, else None."""
    limit = PROVIDER_CHAR_LIMITS.get(provider)
    if limit is None or len(text) <= limit:
        return None
    return (f"Too long for {provider}: {len(text):,} characters, and the cap is {limit:,}. "
            "Nothing was sent. Split the job into smaller ones, or list fewer FILES.")


def _validated_paths(value: str) -> list[str]:
    paths = [part.strip() for part in value.split(",")]
    if not paths or len(paths) > MAX_FILES or len(paths) != len(set(paths)):
        raise ProtocolError("FILES must list 1 to 32 distinct paths")
    for path in paths:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", path):
            raise ProtocolError("FILES contains an invalid path")
        if any(part.casefold() in {".", "..", ".git"} for part in path.split("/")):
            raise ProtocolError("FILES contains an unsafe path")
    return paths


def parse_generic_job(title: str, body: str) -> dict[str, Any]:
    """Validate a provider-neutral text or code issue envelope.

    Inputs: issue title and body as returned by GitHub.
    Outputs: a normalized job dictionary with task, provider, prompt, target,
    paths, and review readiness.
    Errors: ProtocolError for missing, duplicate, unknown, or unsafe fields.
    """
    if not isinstance(title, str) or not isinstance(body, str):
        raise ProtocolError("title and body must be text")
    if len(title) > 120 or "\n" in title or "\r" in title:
        raise ProtocolError("title is invalid")
    if title.startswith(TEXT_TITLE_PREFIX):
        title_task = "text"
        title_label = TEXT_TITLE_PREFIX
    elif title.startswith(CODE_TITLE_PREFIX):
        title_task = "code"
        title_label = CODE_TITLE_PREFIX
    else:
        raise ProtocolError("title must use a Builder-Text or Builder-Code prefix")
    if not title[len(title_label):].strip():
        raise ProtocolError("title description is empty")

    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != PROTOCOL:
        raise ProtocolError("missing universal job protocol header")
    marker_rows = [index for index, line in enumerate(lines) if line == "PROMPT:"]
    if len(marker_rows) != 1:
        raise ProtocolError("body must contain one PROMPT marker")
    marker = marker_rows[0]
    prompt = "\n".join(lines[marker + 1:]).strip()
    if not prompt:
        raise ProtocolError("prompt is empty")
    if any(secret.casefold() in prompt.casefold() for secret in SECRET_MARKERS):
        raise ProtocolError("prompt contains a blocked credential marker")

    fields: dict[str, list[str]] = {}
    for line in lines[1:marker]:
        if not line.strip():
            continue
        key, separator, value = line.partition(":")
        if not separator:
            raise ProtocolError("header line must be KEY: value")
        key = key.strip().upper()
        if key not in {"TASK", "PROVIDER", "TARGET", "FILES", "READY"}:
            raise ProtocolError("unknown routing field")
        fields.setdefault(key, []).append(value.strip())
    if any(len(values) != 1 for values in fields.values()):
        raise ProtocolError("routing fields may appear only once")
    for required in ("TASK", "PROVIDER"):
        if required not in fields:
            raise ProtocolError(f"missing {required} field")
    task = fields["TASK"][0].casefold()
    if task not in {"text", "code"} or task != title_task:
        raise ProtocolError("TASK must match the title prefix")
    provider_name = fields["PROVIDER"][0].casefold()
    if provider_name not in ALLOWED_PROVIDERS:
        raise ProtocolError("unsupported phone-side provider")
    provider = ALLOWED_PROVIDERS[provider_name]

    target = None
    paths: list[str] = []
    ready = False
    if task == "text":
        if any(name in fields for name in ("TARGET", "FILES", "READY")):
            raise ProtocolError("text jobs cannot include TARGET, FILES, or READY")
    else:
        if "TARGET" not in fields or "FILES" not in fields:
            raise ProtocolError("code jobs require TARGET and FILES")
        target = fields["TARGET"][0]
        if target not in {f"{TARGET_OWNER}/{name}" for name in TARGET_NAMES}:
            raise ProtocolError("TARGET is not an approved project")
        paths = _validated_paths(fields["FILES"][0])
        if "READY" in fields:
            ready_value = fields["READY"][0].casefold()
            if ready_value not in {"yes", "no"}:
                raise ProtocolError("READY must be yes or no")
            ready = ready_value == "yes"

    validate_provider_content(provider, title, prompt, target or "", *paths)

    return {
        "protocol": PROTOCOL,
        "task": task,
        "provider": provider,
        "target": target,
        "files": paths,
        "ready": ready,
        "prompt": prompt,
    }


# Micah, 17 Dec 2026: "do not add made by or anything like that it's clear that it's handoff script".
# A handoff is his own copy-paste request, so the attribution trailers that bots add to issue bodies
# (Claude Code's "Generated by"/"Generated with" lines, Co-Authored-By) never reach a chatbot.
_ATTRIBUTION_LINE = re.compile(
    r"^[ \t]*(?:\U0001F916[ \t]*)?_?[ \t]*Generated (?:by|with) \[?Claude Code\]?(?:\([^)\s]*\))?[ \t]*_?[ \t]*$"
    r"|^[ \t]*Co-Authored-By:.*$",
    re.IGNORECASE,
)


def strip_attribution(body: str) -> str:
    """Remove attribution lines (and the --- rule just above them) from the end of a body.

    Inputs: an issue body or prompt. Outputs: the same text without trailing attribution;
    unchanged when it has none. Errors: none.
    """
    lines = body.splitlines(keepends=True)
    end, found = len(lines), False
    while end > 0:
        line = lines[end - 1].rstrip("\r\n")
        if not line.strip():
            end -= 1
        elif _ATTRIBUTION_LINE.match(line):
            found, end = True, end - 1
        elif found and line.strip() == "---":
            end -= 1
            break
        else:
            break
    return "".join(lines[:end]) if found else body

