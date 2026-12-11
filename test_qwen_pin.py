"""Qwen pin lock (Owner, 11 Dec 2026: "make sure it stays on qwen4").

Fails if the pinned model changes from Qwen4-Max, if the page guard stops holding or
correcting a cheaper model, or if AGENTS.md loses the rule. Changing any of this needs the
Owner's own yes (AGENTS.md rule 6).
"""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE / "phone-agent"
PIN_SOURCE = APP / "app/src/main/java/local/deepseek/agent/QwenPin.java"


class QwenPinTests(unittest.TestCase):
    def test_pin_is_qwen4_max(self):
        match = re.search(r'static final String REQUIRED = "([^"]+)";', PIN_SOURCE.read_text())
        self.assertIsNotNone(match)
        self.assertEqual(match[1], "Qwen4-Max")

    def test_agents_rule_keeps_the_pin(self):
        rules = (HERE / "AGENTS.md").read_text()
        self.assertIn("6. **Qwen stays on Qwen4-Max.**", rules)

    def test_qwen_pin_java_checks_pass(self):
        with tempfile.TemporaryDirectory() as out:
            subprocess.run(["javac", "-d", out, str(PIN_SOURCE),
                            str(APP / "test/local/deepseek/agent/QwenPinTest.java")],
                           check=True, capture_output=True)
            run = subprocess.run(["java", "-cp", out, "local.deepseek.agent.QwenPinTest"],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_qwen_page_guard_checks_pass(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed; run `pkg install nodejs` (Termux) to run the Qwen guard checks")
        run = subprocess.run([node, str(APP / "test-qwen-pin.cjs")], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Qwen pin guard checks passed", run.stdout)


if __name__ == "__main__":
    unittest.main()
