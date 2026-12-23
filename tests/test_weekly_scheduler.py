"""Independent weekly web scheduling, with no report generation or model calls."""
from datetime import datetime
import tempfile
import unittest
from unittest.mock import Mock, patch

import web_server
from test_phase_fixes import _make_tmp_config


class WeeklySchedule(unittest.TestCase):
    def test_weekly_only_and_duplicate_tick(self):
        runner = web_server.TaskRunner({"web": {"enable_weekly_scheduler": True}})
        runner.start_run = Mock(return_value=(True, "task"))
        for day in [19, 20, 20]:
            runner._scheduler_tick(datetime(2026, 12, day, 18, 0), "18:00")
        runner.start_run.assert_called_once_with(
            trigger="schedule", mode="weekly", date_str="2026-12-20")

    def test_same_minute_waits_for_daily_without_losing_week(self):
        runner = web_server.TaskRunner({
            "web": {"enable_weekly_scheduler": True, "enable_scheduler": True},
            "scheduler": {"weekly_time": "23:59", "weekly_day": 6},
        })
        runner.start_run = Mock(side_effect=[(True, "daily"), (False, "busy"), (True, "weekly")])
        runner._scheduler_tick(datetime(2026, 12, 20, 23, 59), "23:59")
        runner._scheduler_tick(datetime(2026, 12, 21, 0, 0), "23:59")
        self.assertEqual(runner.start_run.call_count, 3)
        runner.start_run.assert_called_with(trigger="schedule", mode="weekly", date_str="2026-12-20")

    def test_save_and_validate(self):
        with tempfile.TemporaryDirectory() as root:
            ctx = web_server.WebContext(_make_tmp_config(root))
            try:
                with patch.object(ctx.runner, "start_scheduler") as start:
                    for key, value in [("scheduler.weekly_day", 7), ("scheduler.weekly_time", "25:00"),
                                       ("web.enable_weekly_scheduler", "false")]:
                        self.assertEqual(web_server._save_settings(ctx, {key: value})[1], 400)
                    start.assert_not_called()
                    payload = {"web.enable_weekly_scheduler": True, "scheduler.weekly_day": 0,
                               "scheduler.weekly_time": "12:15"}
                    self.assertEqual(web_server._save_settings(ctx, payload)[1], 200)
                    start.assert_called_once()
                    settings = web_server._settings_view(ctx)
                    self.assertTrue(settings["web"]["enable_weekly_scheduler"])
                    self.assertFalse(settings["web"]["enable_scheduler"])
                    self.assertEqual(settings["scheduler"]["weekly_day"], 0)
                    self.assertEqual(settings["scheduler"]["weekly_time"], "12:15")
            finally:
                ctx.db.close()
