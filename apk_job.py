"""Run one fixed Android build from a locally approved bridge revision."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


BUILD_TITLE = "[Build-APK]"
# Version 2 names the exact commit to build. Workers from before 11 Dec 2026 accept
# only the bare version 1 text, so they refuse a version 2 request and can never
# build an old app again.
BUILD_BODY_PREFIX = "PHONE-BRIDGE-BUILD-APK/2 commit="
BUILD_BODY_RE = re.compile(r"PHONE-BRIDGE-BUILD-APK/2 commit=([0-9a-f]{40})")
BRIDGE_REPO = "someonee12345678-hue/deepseek-phone-bridge"
APK_PATH = Path("phone-agent/app/build/outputs/apk/debug/app-debug.apk")
# The software factory (factory.json, .github/workflows/factory.yml) sets this
# commit status after the tests and the APK build pass in the pinned container.
# Owner, 11 Dec 2026: "we cannot have failed runs ... any failure running into the
# system". The phone only builds commits the factory already built green.
FACTORY_CONTEXT = "Factory"


def factory_state(statuses):
    """Read the factory verdict for one commit from GitHub's combined status.

    Inputs: statuses, the "statuses" list of repos/<repo>/commits/<sha>/status.
    Outputs: "success", "failure", "error" or "pending"; "missing" when the
        factory has not reported on this commit yet.
    Errors: none; anything unexpected reads as "missing".
    """
    if not isinstance(statuses, list):
        return "missing"
    for status in statuses:
        if isinstance(status, dict) and status.get("context") == FACTORY_CONTEXT:
            state = status.get("state")
            return state if state in ("success", "failure", "error", "pending") else "missing"
    return "missing"


def build_body(commit):
    """Text of a build request for one exact commit.

    Inputs: commit, the full 40-character commit to build.
    Outputs: the issue body the worker accepts.
    Errors: ValueError when commit is not a full lower-case commit id.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
        raise ValueError("a build request needs the full 40-character commit")
    return BUILD_BODY_PREFIX + commit


def requested_commit(body):
    """The commit a build request asks for, or None when the text is not a version 2 request.

    The request must be the first line, on its own, exactly. Anything after it is
    ignored, so a footer some clients staple to an issue body (a horizontal rule
    and an attribution line) no longer makes a valid request unreadable. A second
    marker anywhere in the body is refused instead of guessed at: one issue asks
    for one build.

    Inputs: body, the issue body.
    Outputs: the 40-character commit, or None.
    Errors: none.
    """
    text = (body or "").strip()
    if not text:
        return None
    first, _, rest = text.partition("\n")
    match = BUILD_BODY_RE.fullmatch(first.strip())
    if not match or BUILD_BODY_PREFIX in rest:
        return None
    return match[1]


class ApkBuildError(RuntimeError):
    pass


class StaleWorkerError(ApkBuildError):
    pass


def checkout_head(source):
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=source, text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ApkBuildError("The worker must run from a Git checkout of the bridge.") from exc


def require_current_head(source, approved_head):
    head = checkout_head(source)
    if head != approved_head:
        raise StaleWorkerError(
            f"Worker is older than the checkout (running {approved_head}, checkout {head}); restart the worker"
        )


def run_step(args, cwd, log, *, timeout=120, env=None):
    try:
        subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log,
                       stderr=subprocess.STDOUT, check=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        raise ApkBuildError(f"{args[0]} timed out.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ApkBuildError(f"{args[0]} failed. See the local build log.") from exc


def verify_source(source):
    try:
        origin = subprocess.check_output(
            ["git", "remote", "get-url", "origin"], cwd=source, text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ApkBuildError("The worker must run from a Git checkout of the bridge.") from exc
    head = checkout_head(source)
    allowed_origins = {
        f"https://github.com/{BRIDGE_REPO}.git",
        f"https://github.com/{BRIDGE_REPO}",
        f"git@github.com:{BRIDGE_REPO}.git",
        f"git@github.com:{BRIDGE_REPO}",
    }
    if origin not in allowed_origins or not re.fullmatch("[0-9a-f]{40}", head):
        raise ApkBuildError("The worker checkout is not the expected bridge repository.")
    return head


def build_apk(source, approved_head, number, state_dir, downloads):
    if not downloads.is_dir():
        raise ApkBuildError("Termux cannot see Downloads. Check its storage permission.")
    if type(number) is not int or number < 1 or not re.fullmatch("[0-9a-f]{40}", approved_head):
        raise ApkBuildError("Invalid locally approved build revision or issue number.")
    require_current_head(source, approved_head)
    state_dir.mkdir(parents=True, exist_ok=True)
    log_path = state_dir / f"apk-build-{number}.log"
    with tempfile.TemporaryDirectory(prefix="phone-bridge-apk-") as temporary:
        work = Path(temporary)
        checkout = work / "checkout"
        with log_path.open("xb") as log:
            run_step(["git", "-c", "core.hooksPath=/dev/null", "clone", "--local",
                      "--no-hardlinks", "--no-checkout", "--", str(source), str(checkout)],
                     work, log)
            run_step(["git", "-c", "core.hooksPath=/dev/null", "checkout", "--detach",
                      approved_head], checkout, log)
            try:
                require_current_head(source, approved_head)
            except StaleWorkerError:
                log_path.unlink()
                raise
            env = {**os.environ, "PHONE_BRIDGE_BUILD_JOB": "1"}
            run_step(["bash", "phone-agent/build-on-termux.sh"], checkout, log,
                     timeout=3600, env=env)
            apk = checkout / APK_PATH
            if not apk.is_file() or not apk.stat().st_size:
                raise ApkBuildError("The build finished without the expected APK.")
            run_step(["apksigner", "verify", str(apk)], checkout, log)
        filename = f"ChatbotFolderAgent-{approved_head[:10]}-issue-{number}.apk"
        destination = downloads / filename
        with apk.open("rb") as source_apk:
            digest = hashlib.file_digest(source_apk, "sha256").hexdigest()
        fd, staging = tempfile.mkstemp(prefix=".phone-bridge-", dir=downloads)
        try:
            with os.fdopen(fd, "wb") as output, apk.open("rb") as source_apk:
                shutil.copyfileobj(source_apk, output)
            if destination.exists() or destination.is_symlink():
                raise ApkBuildError("An APK already exists for this job. It was preserved.")
            os.replace(staging, destination)
        finally:
            Path(staging).unlink(missing_ok=True)
    return f"APK built and signature verified. Downloads/{filename}\nSource: {approved_head}\nSHA-256: {digest}"
