"""Factory check: a Java change must raise versionCode (AGENTS.md rule 5).

The phone only installs a build whose versionCode is higher than the one it
has, so a Java fix that keeps the old number never reaches the phone. This
check compares the change with its base and fails with a plain repair line
when Java files changed but versionCode did not go up.

Base: the merge-base with origin/main. When that is HEAD itself and nothing
is uncommitted (a push to main), the base is HEAD's first parent, so the
merge that just landed is checked. Uncommitted and new files count, because
Codex CI checks its edits before committing them.

Prints "VERSION OK" and exits 0 when the rule holds (or there is no base to
compare with); prints the problem and exits 1 otherwise.
"""

import re
import subprocess
import sys
from pathlib import Path

GRADLE = "phone-agent/app/build.gradle"
VERSION = re.compile(r"^\s*versionCode\s+(\d+)", re.MULTILINE)


def git(repo, *args):
    """Run git in repo; return (exit code, stripped stdout)."""
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return proc.returncode, proc.stdout.strip()


def version_code(text):
    """The versionCode in build.gradle text, or None."""
    found = VERSION.search(text or "")
    return int(found.group(1)) if found else None


def find_base(repo):
    """The commit this change is measured against, or None."""
    code, head = git(repo, "rev-parse", "HEAD")
    if code:
        return None
    code, base = git(repo, "merge-base", "HEAD", "origin/main")
    if code:
        base = head
    _, dirty = git(repo, "status", "--porcelain")
    if base == head and not dirty:
        code, parent = git(repo, "rev-parse", "--verify", "-q", "HEAD^1")
        return parent if code == 0 else None
    return base


def check(repo):
    """Return (ok, message) for the repository at repo."""
    repo = Path(repo)
    base = find_base(repo)
    if not base:
        return True, "VERSION OK (no earlier commit to compare with)"
    _, changed = git(repo, "diff", "--name-only", base, "--", "phone-agent")
    _, new = git(repo, "ls-files", "--others", "--exclude-standard", "--", "phone-agent")
    java = sorted({p for p in (changed + "\n" + new).splitlines() if p.endswith(".java")})
    if not java:
        return True, "VERSION OK (no Java changes)"
    _, old_text = git(repo, "show", base + ":" + GRADLE)
    gradle = repo / GRADLE
    before = version_code(old_text)
    after = version_code(gradle.read_text(encoding="utf-8") if gradle.is_file() else "")
    if before is None or after is None or after > before:
        return True, f"VERSION OK (versionCode {before} -> {after})"
    return False, (f"Java changed ({', '.join(java[:5])}) but versionCode stayed {after} in {GRADLE}. "
                   f"Fix: raise versionCode to {before + 1} and bump versionName in {GRADLE} (AGENTS.md rule 5).")


if __name__ == "__main__":
    ok, message = check(sys.argv[1] if len(sys.argv) > 1 else ".")
    print(message)
    sys.exit(0 if ok else 1)
