import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import bridge


def at(local, zone=None):
    return datetime.fromisoformat(local).replace(tzinfo=zone or bridge.pacing_zone()).timestamp()


class PacingTests(unittest.TestCase):
    def test_gap_hour_day_and_fallback_midnight(self):
        with patch.dict(sys.modules, {"zoneinfo": None}):
            zone = bridge.pacing_zone()
        start = at("2026-12-10T16:15:00", zone)
        settings = bridge.pacing_settings({"per_hour": 2, "per_day": 3})
        window = bridge.pacing_window
        self.assertEqual(window("Qwen", [start], settings, [], start + 299, zone),
                         (1, 3, start + 300))
        self.assertEqual(window("Qwen", [start, start + 300], settings, [], start + 600, zone),
                         (2, 3, start + 3600))
        midnight = at("2026-12-11T00:00:00", zone)
        sends = [start, start + 3600, midnight - 600]
        self.assertEqual(window("Qwen", sends, settings, [], midnight - 1, zone), (3, 3, midnight))
        self.assertEqual(window("Qwen", sends, settings, [], midnight, zone), (0, 3, midnight))

    def test_learning_recovers_without_resetting_todays_cap_on_another_warning(self):
        zone = bridge.pacing_zone()
        warnings = [{"date": "2026-12-10", "count": 7, "warning": "Too many requests"}]
        settings = bridge.pacing_settings({"per_day": 7})
        for day, cap in [(10, 7), (11, 5), (12, 6), (13, 7), (14, 7)]:
            now = at(f"2026-12-{day}T09:00:00")
            self.assertEqual(bridge.pacing_window("Qwen", [], settings, warnings, now, zone)[1], cap)
        warnings.append({"date": "2026-12-11", "count": 0, "warning": "Usage limit"})
        self.assertEqual(bridge.pacing_window("Qwen", [], settings, warnings,
                                            at("2026-12-11T10:00:00"), zone)[1], 5)
        self.assertEqual(bridge.pacing_window("Qwen", [], settings, warnings,
                                            at("2026-12-12T10:00:00"), zone)[1], 1)

    def test_clamps_settings_and_writes_phone_counter_to_status(self):
        self.assertEqual(bridge.pacing_settings({"min_gap_minutes": 0, "per_hour": 99, "per_day": 999}),
                         {"min_gap_minutes": 1, "per_hour": 30, "per_day": 200})
        now = at("2026-12-10T16:15:00")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / "chat-pacing-qwen.json"
            phone = {"schema": 1, "sends": [now - offset * 3600 for offset in range(7)]}
            for warning, suffix in [("", "next 16:20"), ("Usage limit", "paused: Usage limit")]:
                path.write_text(json.dumps({**phone, "paused": warning}))
                bridge.write_status(folder, {}, {"jobs": {}}, set(), now=now)
                status = json.loads((folder / bridge.STATUS_FILE).read_text())
                self.assertEqual(status["pacing"]["Qwen"]["text"], f"Qwen 7/30 today · {suffix}")

    def test_wait_comment_once_across_polls_and_job_stays_queued(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            state_path = folder / "state.json"
            now = at("2026-12-10T16:15:00")
            (folder / "chat-pacing-qwen.json").write_text(json.dumps({"schema": 1, "sends": [now]}))
            issue = {"number": 2, "title": "[Qwen] Pacing fixture",
                     "author": {"login": "owner"}, "body": f"{bridge.PROTOCOL}\nPROMPT:\nSummarize a poem."}
            with patch.object(bridge, "existing_result_marker", return_value=False), \
                 patch.object(bridge, "run_gh") as gh, patch.object(bridge.time, "time") as clock:
                for offset in (0, 30, 299, 300):
                    clock.return_value = now + offset
                    bridge.process_issue(issue, "o/r", "owner", folder, folder, None,
                                         bridge.read_state(state_path), state_path)
                    self.assertEqual((folder / bridge.make_input_name(2)).exists(), offset == 300)
            gh.assert_called_once()
            self.assertIn("Waiting: Qwen pacing, next send after 16:20.", gh.call_args.args[0][-1])

    def test_warning_holds_the_queue_until_manually_cleared(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            state_path = folder / "state.json"
            now = at("2026-12-14T11:00:00")
            path = folder / "chat-pacing-qwen.json"
            state = {"schema": 1, "sends": [], "paused": "Usage limit",
                     "warnings": [{"date": "2026-12-10", "count": 2, "warning": "Usage limit"}]}
            issue = {"number": 3, "title": "[Qwen] Pacing fixture",
                     "author": {"login": "owner"}, "body": f"{bridge.PROTOCOL}\nPROMPT:\nSummarize a poem."}

            def poll():
                path.write_text(json.dumps(state))
                bridge.process_issue(issue, "o/r", "owner", folder, folder, None,
                                     bridge.read_state(state_path), state_path)
                return (folder / bridge.make_input_name(3)).exists()

            with patch.object(bridge.time, "time", return_value=now):
                self.assertFalse(poll())
                state["paused"] = ""
                self.assertTrue(poll())
