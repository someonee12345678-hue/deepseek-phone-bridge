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
                         (1, 3, start + 900))
        self.assertEqual(window("Qwen", [start, start + 300], settings, [], start + 600, zone),
                         (2, 3, start + 3600))
        midnight = at("2026-12-11T00:00:00", zone)
        sends = [start, start + 3600, midnight - 600]
        # The last send is 10 minutes before midnight, so the 15-minute gap now reaches past the
        # daily reset: the cap clearing at midnight no longer releases a send early.
        self.assertEqual(window("Qwen", sends, settings, [], midnight - 1, zone), (3, 3, midnight + 300))
        self.assertEqual(window("Qwen", sends, settings, [], midnight, zone), (0, 3, midnight + 300))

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
            for warning, suffix in [("", "next 16:30"), ("Usage limit", "paused: Usage limit")]:
                path.write_text(json.dumps({**phone, "paused": warning}))
                bridge.write_status(folder, {}, {"jobs": {}}, set(), now=now)
                status = json.loads((folder / bridge.STATUS_FILE).read_text())
                self.assertEqual(status["pacing"]["Qwen"]["text"], f"Qwen 7/12 today · {suffix}")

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
                for offset in (0, 30, 899, 900):
                    clock.return_value = now + offset
                    bridge.process_issue(issue, "o/r", "owner", folder, folder, None,
                                         bridge.read_state(state_path), state_path)
                    self.assertEqual((folder / bridge.make_input_name(2)).exists(), offset == 900)
            gh.assert_called_once()
            self.assertIn("Waiting: Qwen pacing, next send after 16:30.", gh.call_args.args[0][-1])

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


class OneBudgetTests(unittest.TestCase):
    """The 17 Dec 2026 suspension: every sender must share one budget and one gap."""

    def test_phone_and_bridge_sends_share_one_daily_budget(self):
        zone = bridge.pacing_zone()
        now = at("2026-12-10T20:00:00", zone)
        settings = bridge.pacing_settings({})
        cap = settings["per_day"]
        # Half the day's sends came from the phone, half from the bridge, none within two minutes
        # of another. Together they are exactly the cap, so the next send must wait for midnight.
        phone = [at("2026-12-10T09:00:00", zone) + i * 1800 for i in range(cap // 2)]
        handoffs = [at("2026-12-10T14:00:00", zone) + i * 1800 for i in range(cap - cap // 2)]
        merged = bridge.merge_sends(handoffs, phone)
        self.assertEqual(len(merged), cap)
        count, reported_cap, next_at = bridge.pacing_window("DeepSeek", merged, settings, [], now, zone)
        self.assertEqual((count, reported_cap), (cap, cap))
        self.assertGreaterEqual(next_at, at("2026-12-11T00:00:00", zone))

    def test_the_same_job_seen_by_both_senders_counts_once(self):
        zone = bridge.pacing_zone()
        now = at("2026-12-10T12:00:00", zone)
        # The bridge releases a job and the phone reports sending it seconds later: one send.
        self.assertEqual(bridge.merge_sends([now], [now + 5]), [now])
        # Two real sends a full gap apart stay two.
        self.assertEqual(len(bridge.merge_sends([now], [now + 900])), 2)

    def test_gap_holds_across_senders(self):
        zone = bridge.pacing_zone()
        now = at("2026-12-10T12:00:00", zone)
        settings = bridge.pacing_settings({})
        gap = settings["min_gap_minutes"] * 60
        # A bridge release, then a phone send 5 minutes later: the next send waits a full gap
        # after the later one, not after whichever list is consulted.
        merged = bridge.merge_sends([now], [now + 300])
        next_at = bridge.pacing_window("Qwen", merged, settings, [], now + 300, zone)[2]
        self.assertEqual(next_at, now + 300 + gap)


class LeaseTests(unittest.TestCase):
    """One send in flight per chatbot, whoever asks: bridge, phone app, or anything else."""

    def test_second_sender_is_refused_while_the_lease_is_held(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            now = at("2026-12-10T12:00:00")
            self.assertTrue(bridge.take_lease(folder, "DeepSeek", 1, now))
            # A different job, and a different sender, is refused while #1 is in flight.
            self.assertFalse(bridge.take_lease(folder, "DeepSeek", 2, now + 1))
            # The holder itself may carry on.
            self.assertTrue(bridge.take_lease(folder, "DeepSeek", 1, now + 1))
            # Another chatbot is unaffected.
            self.assertTrue(bridge.take_lease(folder, "Qwen", 2, now + 1))

    def test_lease_is_released_and_expires(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            now = at("2026-12-10T12:00:00")
            bridge.take_lease(folder, "DeepSeek", 1, now)
            # Another job cannot release someone else's lease.
            bridge.drop_lease(folder, "DeepSeek", 2)
            self.assertFalse(bridge.take_lease(folder, "DeepSeek", 2, now + 1))
            bridge.drop_lease(folder, "DeepSeek", 1)
            self.assertTrue(bridge.take_lease(folder, "DeepSeek", 2, now + 1))

    def test_a_stuck_lease_expires_instead_of_blocking_for_ever(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            now = at("2026-12-10T12:00:00")
            bridge.take_lease(folder, "DeepSeek", 1, now)
            self.assertFalse(bridge.take_lease(folder, "DeepSeek", 2, now + bridge.LEASE_SECONDS - 1))
            self.assertTrue(bridge.take_lease(folder, "DeepSeek", 2, now + bridge.LEASE_SECONDS + 1))

    def test_lease_outlasts_the_pacing_gap(self):
        # If the lease expired sooner than the gap, a stuck job would free a second send early.
        self.assertGreater(bridge.LEASE_SECONDS, bridge.HANDOFF_INTERVAL_SECONDS)
