"""Android's java.util.regex rejects some flags that desktop Java accepts.

Pattern.UNICODE_CHARACTER_CLASS and Pattern.CANON_EQ throw IllegalArgumentException on
Android, so a class that compiles such a pattern in a static field crashes the app the
first time it is touched (Folder Agent 0.7.3 to 0.7.5 crashed this way in ChatPolicy).
The JVM tests can't see this, so this test reads the app's Java source instead.
"""
import re
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "phone-agent" / "app" / "src"
UNSUPPORTED_FLAGS = ("UNICODE_CHARACTER_CLASS", "CANON_EQ")
INLINE_U = re.compile(r'"\(\?[a-zA-Z]*U')


class AndroidRegexFlagsTest(unittest.TestCase):
    def test_no_android_unsupported_pattern_flags(self):
        problems = []
        for path in sorted(SOURCE.rglob("*.java")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if any(f"Pattern.{flag}" in line for flag in UNSUPPORTED_FLAGS) or INLINE_U.search(line):
                    problems.append(f"{path.relative_to(SOURCE)}:{number}: {line.strip()}")
        self.assertEqual(problems, [], "regex flags Android does not support:\n" + "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
