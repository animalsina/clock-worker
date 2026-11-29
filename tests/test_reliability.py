"""Regression tests for persistence and audio detection; no desktop required."""
import datetime as dt
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from test_workbreak_guard import make_app
import workbreak_guard as wg


class PersistenceTests(unittest.TestCase):
    def test_atomic_private_json_and_failed_write(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            wg.write_private_json(path, {"old": 1})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(TypeError):
                wg.write_private_json(path, {"invalid": object()})
            self.assertEqual(json.loads(path.read_text()), {"old": 1})
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_snapshot_is_independent(self):
        app = make_app()
        app.activity_log["days"]["2026-11-27"] = {"work_seconds": 42}
        snapshot = app._activity_log_snapshot()
        app.activity_log["days"]["2026-11-27"]["work_seconds"] = 43
        self.assertEqual(snapshot["days"]["2026-11-27"]["work_seconds"], 42)

    def test_malformed_active_days_preserve_valid_values(self):
        settings = wg.Settings(active_days=[3, "1", None, "bad", 3, 7])
        settings.sanitize()
        self.assertEqual(settings.active_days, [1, 3])

    def test_settings_ignore_method_names(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps({"save": "invalid", "work_minutes": 45}))
            with patch.object(wg, "CONFIG_DIR", path.parent), patch.object(wg, "CONFIG_FILE", path):
                loaded = wg.Settings.load()
                self.assertEqual(loaded.work_minutes, 45)
                self.assertTrue(callable(loaded.save))

    def test_corrupt_activity_log_preserved(self):
        app = make_app()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "activity-log.json"
            path.write_text("{broken")
            with patch.object(wg, "ACTIVITY_LOG_FILE", path):
                self.assertEqual(app._load_activity_log()["days"], {})
            files = list(path.parent.glob("activity-log.json.broken.*.json"))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].read_text(), "{broken")

    def test_stale_runtime_writer_cannot_replace_current_state(self):
        app = make_app(_runtime_write_lock=threading.Lock(), _runtime_write_generation=2)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "runtime.json"
            path.write_text('{"current": true}')
            with patch.object(wg, "RUNTIME_STATE_FILE", path), patch.object(wg.GLib, "idle_add"):
                app._runtime_write_worker(1, {"stale": True})
            self.assertEqual(json.loads(path.read_text()), {"current": True})

    def test_exit_does_not_overwrite_restored_runtime(self):
        app = make_app(_restored_data_pending_restart=True)
        app._save_runtime_state_sync_for_exit()

    def test_invalid_backup_history_rejected(self):
        payload = {"backup_format": "workbreak-guard-portable-json", "schema_version": 1,
                   "data": {"settings.json": {}, "activity-log.json": {"days": []}}}
        with self.assertRaises(ValueError):
            wg.WorkBreakApp._validate_backup_payload(payload)


class SlackDetectionTests(unittest.TestCase):
    def test_backend_failure_does_not_end_active_call(self):
        app = make_app(slack_call_stream_present=True,
                       slack_call_end_missing_since=None,
                       slack_call_tracking_active=True)
        app.settings.slack_call_tracking_enabled = True
        app._apply_slack_call_detection(False, "Rilevamento non riuscito: timeout")
        self.assertTrue(app.slack_call_stream_present)
        self.assertIsNone(app.slack_call_end_missing_since)



class BackupRetryTests(unittest.TestCase):
    def test_local_backup_is_private_and_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.json"
            destination = Path(folder) / "backup.json"
            source.write_bytes(b'{"valid": true}')
            wg.WorkBreakApp._write_local_backup_file(source, destination)
            self.assertEqual(destination.read_bytes(), source.read_bytes())
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
            self.assertEqual(set(Path(folder).iterdir()), {source, destination})

    def test_failed_scheduled_backup_can_retry_after_cooldown(self):
        app = make_app(_backup_next_check_monotonic=0.0,
                       _backup_attempted_targets={"local:daily:2026-11-26"})
        settings = wg.Settings(google_drive_backup_frequency="daily",
                               google_drive_backup_folder_uri="",
                               local_backup_enabled=True)
        captured = []
        def start(**kwargs):
            captured.append(kwargs)
            return True
        app.backup_data_async = start
        now = dt.datetime(2026, 11, 27, 10)
        with patch.object(wg.Settings, "load", return_value=settings), \
                patch.object(wg.time, "monotonic", return_value=100.0):
            app._check_scheduled_backup(now)
            self.assertEqual(app._backup_attempted_targets, {"local:daily:2026-11-27"})
            captured[0]["on_complete"](False, "offline")
            self.assertEqual(app._backup_attempted_targets, set())
            self.assertEqual(app._backup_next_check_monotonic, 400.0)
            app._check_scheduled_backup(now)
            self.assertEqual(len(captured), 1)
        with patch.object(wg.Settings, "load", return_value=settings), \
                patch.object(wg.time, "monotonic", return_value=401.0):
            app._check_scheduled_backup(now)
        self.assertEqual(len(captured), 2)


class TimerRegressionTests(unittest.TestCase):
    def test_fractional_delays_accumulate_without_drift(self):
        steps, rest = wg.elapsed_tick_budget(10, 100, 10.75, 100.75)
        self.assertEqual(steps, 0)
        steps, rest = wg.elapsed_tick_budget(10.75, 100.75, 12.5, 102.5, rest)
        self.assertEqual(steps, 2)
        self.assertAlmostEqual(rest, 0.5)

    def test_suspend_and_clock_jump_do_not_add_work(self):
        for current_mono, current_wall in [(70, 160), (11, 3600), (11, 90), (9, 99)]:
            with self.subTest(mono=current_mono, wall=current_wall):
                self.assertEqual(wg.elapsed_tick_budget(10, 100, current_mono, current_wall, 0.9), (0, 0.0))

    def test_tick_replays_short_delay_and_skips_suspend(self):
        app = make_app(_tick_last_mono=10.0, _tick_last_wall=100.0,
                       _tick_remainder=0.0)
        from unittest.mock import Mock
        app._tick_one_second = Mock(return_value=True)
        with patch.object(wg.time, "monotonic", return_value=13.0), patch.object(wg.time, "time", return_value=103.0):
            self.assertTrue(app.tick())
        self.assertEqual(app._tick_one_second.call_count, 3)
        with patch.object(wg.time, "monotonic", return_value=100.0), patch.object(wg.time, "time", return_value=1000.0):
            app.tick()
        self.assertEqual(app._tick_one_second.call_count, 3)

    def test_invalid_runtime_schema_preserves_original(self):
        app = make_app(_runtime_write_lock=threading.Lock(),
                       _runtime_write_generation=0, _runtime_write_pending=None)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "runtime.json"
            original = '{"schema_version":"broken"}'
            path.write_text(original)
            with patch.object(wg, "RUNTIME_STATE_FILE", path):
                self.assertFalse(app._restore_runtime_state(dt.datetime(2026, 11, 27, 10)))
            self.assertFalse(path.exists())
            files = list(path.parent.glob("runtime.json.broken.*.json"))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].read_text(), original)


class AccountingAndRestoreTests(unittest.TestCase):
    def test_calendar_change_reallocates_existing_extra_to_tasks(self):
        from test_workbreak_guard import set_day
        day = dt.date(2026, 11, 27)
        app = make_app(settings_window=None)
        stats = set_day(app, day, work_seconds=3600, activity_totals=[
            {"text": "Sviluppo", "project": "Test", "work_seconds": 3000, "extra_seconds": 0}
        ])
        settings = wg.Settings(custom_days_off=[{"start": day.isoformat(), "end": day.isoformat(), "kind": "vacation"}])
        app.apply_calendar_settings(settings)
        self.assertEqual(stats["activity_totals"][0]["extra_seconds"], 3000)
        self.assertEqual(stats["unclassified_extra_seconds"], 600)
        self.assertEqual(stats["work_seconds"], 3600)

    def test_restore_safety_contains_live_not_stale_state(self):
        app = make_app()
        app.activity_log["days"]["2026-11-27"] = {"work_seconds": 42}
        app._runtime_state_payload = lambda: {"work_remaining": 10}
        app._build_backup_payload = lambda _kind: {"data": {"activity-log.json": {}, "runtime-state.json": {}}}
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(wg, "RESTORE_SAFETY_DIR", Path(folder)):
                path = app._write_local_restore_safety_backup()
            data = json.loads(path.read_text())["data"]
            self.assertEqual(data["activity-log.json"]["days"]["2026-11-27"]["work_seconds"], 42)
            self.assertEqual(data["runtime-state.json"]["work_remaining"], 10)

    def test_stale_audio_probe_ignored_after_settings_change(self):
        app = make_app(_slack_detection_generation=3, slack_call_stream_present=True,
                       slack_call_last_detection_detail="current")
        app.settings.slack_call_tracking_enabled = True
        app._apply_slack_call_detection(False, "old probe", generation=2)
        self.assertTrue(app.slack_call_stream_present)
        self.assertEqual(app.slack_call_last_detection_detail, "current")



class IntegrationRegressionTests(unittest.TestCase):
    def test_work_and_pause_accounting_keep_project_totals(self):
        day = dt.date(2026, 11, 27)
        app = make_app(current_project="Project A")
        app._touch_stats = lambda: None
        app._record_work_seconds(day, 120)
        app.current_project = "Project B"
        app._record_work_seconds(day, 80)
        app._record_break_seconds(day, 60, credited=True)
        app._record_break_seconds(day, 30, credited=False)
        stats = app.activity_log["days"][day.isoformat()]
        self.assertEqual(stats["work_seconds"], 200)
        self.assertEqual(stats["break_seconds"], 90)
        self.assertEqual(stats["credited_break_seconds"], 60)
        self.assertEqual({x["project"]: x["work_seconds"] for x in stats["activity_totals"]},
                         {"Project A": 120, "Project B": 80})

    def test_gio_helper_retains_previous_remote_backup(self):
        import hashlib
        import os
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            remote = root / "remote.json"
            source = root / "source.json"
            previous = {"backup_format": "workbreak-guard-portable-json",
                        "schema_version": 1, "data": {"settings.json": {}}}
            remote.write_text(json.dumps(previous))
            source.write_text(json.dumps({**previous, "created_at": "new"}))
            with patch.dict(os.environ, {"HOME": folder}):
                wg.WorkBreakApp._run_gio_transfer_helper("write", str(source), remote.as_uri())
            key = hashlib.sha256(remote.as_uri().encode("utf-8")).hexdigest()
            recovery = root / ".config" / "workbreak-guard" / "remote-recovery" / (key + ".json")
            self.assertEqual(json.loads(recovery.read_text()), previous)
            self.assertEqual(json.loads(remote.read_text())["created_at"], "new")
            self.assertEqual(recovery.stat().st_mode & 0o777, 0o600)



class RestoreJournalTests(unittest.TestCase):
    def test_interrupted_restore_is_replayed_on_next_start(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = {"CONFIG_FILE": root / "settings.json",
                     "ACTIVITY_LOG_FILE": root / "activity-log.json",
                     "RUNTIME_STATE_FILE": root / "runtime-state.json",
                     "RESTORE_JOURNAL_FILE": root / "restore-pending.json"}
            transaction = {"settings.json": {"work_minutes": 30},
                           "activity-log.json": {"days": {}},
                           "runtime-state.json": {"schema_version": 9}}
            with patch.multiple(wg, **paths):
                wg.write_private_json(wg.RESTORE_JOURNAL_FILE, transaction)
                real_write = wg.write_private_json
                def interrupted(path, payload, **kwargs):
                    if path == wg.ACTIVITY_LOG_FILE:
                        raise OSError("simulated disk failure")
                    real_write(path, payload, **kwargs)
                with patch.object(wg, "write_private_json", side_effect=interrupted):
                    with self.assertRaises(OSError):
                        wg.recover_pending_restore()
                self.assertTrue(wg.RESTORE_JOURNAL_FILE.exists())
                self.assertTrue(wg.recover_pending_restore())
                self.assertFalse(wg.recover_pending_restore())
                self.assertEqual(json.loads(wg.CONFIG_FILE.read_text()), transaction["settings.json"])
                self.assertEqual(json.loads(wg.ACTIVITY_LOG_FILE.read_text()), transaction["activity-log.json"])
                self.assertEqual(json.loads(wg.RUNTIME_STATE_FILE.read_text()), transaction["runtime-state.json"])

    def test_journal_removes_old_runtime_when_backup_has_none(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(wg, CONFIG_FILE=root/"settings.json", ACTIVITY_LOG_FILE=root/"activity-log.json",
                                RUNTIME_STATE_FILE=root/"runtime-state.json", RESTORE_JOURNAL_FILE=root/"restore-pending.json"):
                wg.write_private_json(wg.RUNTIME_STATE_FILE, {"old": True})
                wg.write_private_json(wg.RESTORE_JOURNAL_FILE, {"settings.json": {},
                                      "activity-log.json": {"days": {}}, "runtime-state.json": None})
                self.assertTrue(wg.recover_pending_restore())
                self.assertFalse(wg.RUNTIME_STATE_FILE.exists())

    def test_invalid_backup_day_rejected_before_restore(self):
        payload = {"backup_format": "workbreak-guard-portable-json", "schema_version": 1,
                   "data": {"settings.json": {}, "activity-log.json": {"days": {
                       "2026-11-27": {"work_seconds": -1}}}}}
        with self.assertRaises(ValueError):
            wg.WorkBreakApp._validate_backup_payload(payload)



    def test_prepared_restore_remains_until_next_start(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(wg, CONFIG_FILE=root/"settings.json", ACTIVITY_LOG_FILE=root/"activity-log.json",
                                RUNTIME_STATE_FILE=root/"runtime-state.json", RESTORE_JOURNAL_FILE=root/"restore-pending.json"):
                data = {"settings.json": {"work_minutes": 30},
                        "activity-log.json": {"days": {}}, "runtime-state.json": None}
                wg.write_private_json(wg.RESTORE_JOURNAL_FILE, data)
                wg.apply_restore_journal(data, clear=False)
                self.assertTrue(wg.RESTORE_JOURNAL_FILE.exists())
                wg.write_private_json(wg.CONFIG_FILE, {"work_minutes": 99})
                self.assertTrue(wg.recover_pending_restore())
                self.assertEqual(json.loads(wg.CONFIG_FILE.read_text())["work_minutes"], 30)
                self.assertFalse(wg.RESTORE_JOURNAL_FILE.exists())


class NativeSleepTests(unittest.TestCase):
    def test_sleep_freezes_timer_and_resume_drops_elapsed_gap(self):
        from unittest.mock import Mock
        app = make_app(_restored_data_pending_restart=False,
                       slack_call_end_missing_since=None,
                       _tick_last_mono=10.0, _tick_last_wall=100.0, _tick_remainder=0.5)
        app._tick_one_second = Mock(return_value=True)
        app._checkpoint_before_sleep = Mock()
        app._acquire_sleep_inhibitor = Mock()
        with patch.object(wg.time, "monotonic", return_value=11.0), patch.object(wg.time, "time", return_value=101.0):
            app._on_prepare_for_sleep(None, None, None, None, None, wg.GLib.Variant("(b)", (True,)))
        self.assertTrue(app._system_sleeping)
        app._checkpoint_before_sleep.assert_called_once()
        with patch.object(wg.time, "monotonic", return_value=12.0), patch.object(wg.time, "time", return_value=102.0):
            app.tick()
        app._tick_one_second.assert_not_called()
        with patch.object(wg.time, "monotonic", return_value=13.0), patch.object(wg.time, "time", return_value=1000.0):
            app._on_prepare_for_sleep(None, None, None, None, None, wg.GLib.Variant("(b)", (False,)))
            app.tick()
        app._tick_one_second.assert_not_called()
        with patch.object(wg.time, "monotonic", return_value=14.0), patch.object(wg.time, "time", return_value=1001.0):
            app.tick()
        app._tick_one_second.assert_called_once()




    def test_delay_fd_released_only_after_checkpoint(self):
        import os
        from unittest.mock import Mock
        read_fd, write_fd = os.pipe()
        app = make_app(_restored_data_pending_restart=False, _sleep_inhibitor_fd=read_fd)
        def checkpoint():
            os.fstat(read_fd)
        app._checkpoint_before_sleep = Mock(side_effect=checkpoint)
        try:
            app._on_prepare_for_sleep(None, None, None, None, None, wg.GLib.Variant("(b)", (True,)))
            app._checkpoint_before_sleep.assert_called_once()
            self.assertIsNone(app._sleep_inhibitor_fd)
            with self.assertRaises(OSError):
                os.fstat(read_fd)
        finally:
            os.close(write_fd)

    def test_checkpoint_writes_both_files_and_invalidates_old_workers(self):
        from unittest.mock import Mock
        app = make_app(_activity_save_lock=threading.Lock(), _activity_save_generation=3,
                       _activity_save_pending_payload=(3, {}), _runtime_write_lock=threading.Lock(),
                       _runtime_write_generation=5, _runtime_write_pending=(5, {}))
        app._runtime_state_payload = Mock(return_value={"work_remaining": 42})
        app.activity_log["days"]["2026-11-27"] = {"work_seconds": 100}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(wg, CONFIG_DIR=root, ACTIVITY_LOG_FILE=root/"activity.json",
                                RUNTIME_STATE_FILE=root/"runtime.json"):
                app._checkpoint_before_sleep()
                self.assertEqual(json.loads(wg.ACTIVITY_LOG_FILE.read_text())["days"]["2026-11-27"]["work_seconds"], 100)
                self.assertEqual(json.loads(wg.RUNTIME_STATE_FILE.read_text())["work_remaining"], 42)
        self.assertEqual(app._activity_save_generation, 4)
        self.assertEqual(app._runtime_write_generation, 6)
        self.assertIsNone(app._activity_save_pending_payload)
        self.assertIsNone(app._runtime_write_pending)


class HistoricalBalanceTests(unittest.TestCase):
    def test_pruning_keeps_balance_before_and_after_monthly_settlement(self):
        from test_workbreak_guard import set_day
        app = make_app()
        first = dt.date(2023, 1, 1)
        for i in range(731):
            set_day(app, first + dt.timedelta(days=i), day_closed=True,
                    balance_delta_seconds=100 if i == 0 else -1)
        last = first + dt.timedelta(days=730)
        app.activity_log["balance_settlements"] = {
            "2023-02": {"closure_date": "2023-02-01", "closed_extra_seconds": 40}}
        before = app.active_time_balance_seconds(last)
        prior = app.time_balance_before_day_seconds(last)
        app._prune_activity_log_for_save()
        self.assertEqual(len(app.activity_log["days"]), 730)
        self.assertEqual(app.activity_log["archived_balance_deltas"][first.isoformat()], 100)
        self.assertEqual(app.active_time_balance_seconds(last), before)
        self.assertEqual(app.time_balance_before_day_seconds(last), prior)
        app._prune_activity_log_for_save()
        self.assertEqual(app.active_time_balance_seconds(last), before)


class TimerPhaseIntegrationTests(unittest.TestCase):
    def test_work_to_grace_then_pause_and_return_without_double_count(self):
        from unittest.mock import Mock
        day = dt.date(2026, 11, 27)
        now = dt.datetime.combine(day, dt.time(10))
        app = make_app(current_session="morning", current_session_date=day,
                       _restored_data_pending_restart=False,
                       _next_balance_maintenance_monotonic=float("inf"),
                       call_cycle_hold_active=False, in_overtime=False,
                       waiting_session_end=False, waiting_grace_choice=False,
                       waiting_break_start=False, waiting_return=False, in_break=False,
                       in_grace=False, manual_break=False, manual_open_ended_work=False,
                       work_remaining=1, clock=Mock(), break_truncated_by_day_end=False,
                       regular_break_credit_remaining=2, break_credit_eligible_seconds=0,
                       break_credited_seconds=0, break_elapsed=0, return_overrun_seconds=0,
                       manual_break_indefinite=False, break_remaining=1)
        app._save_runtime_state = Mock()
        app._check_scheduled_backup = Mock()
        app._sync_session = Mock()
        app._cap_work_cycle_to_session_end = Mock()
        app._check_daily_target_reached = Mock()
        app._touch_stats = Mock()
        app._show_grace_choice = lambda: setattr(app, "waiting_grace_choice", True)
        app._maybe_beep = Mock()
        app._show_return_activity_prompt = Mock()
        app._update_return_prompt_timing = Mock()
        app._tick_one_second(now)
        self.assertTrue(app.waiting_grace_choice)
        app._tick_one_second(now)
        self.assertEqual(app.activity_log["days"][day.isoformat()]["work_seconds"], 2)
        app.waiting_grace_choice = False
        app.in_break = True
        app._tick_one_second(now)
        self.assertTrue(app.waiting_return)
        self.assertFalse(app.in_break)
        app._tick_one_second(now)
        stats = app.activity_log["days"][day.isoformat()]
        self.assertEqual(stats["work_seconds"], 2)
        self.assertEqual(stats["break_seconds"], 2)
        self.assertEqual(stats["credited_break_seconds"], 2)
        self.assertEqual(app.return_overrun_seconds, 1)



class LiveBackupTests(unittest.TestCase):
    def test_snapshot_captures_live_data_and_is_independent(self):
        from unittest.mock import Mock
        app = make_app()
        app.activity_log["days"]["2026-11-27"] = {"work_seconds": 123}
        app._runtime_state_payload = Mock(return_value={"work_remaining": 17})
        with patch.object(wg.Settings, "load", return_value=app.settings):
            payload = app._build_live_backup_payload("manual")
        app.activity_log["days"]["2026-11-27"]["work_seconds"] = 999
        self.assertEqual(payload["data"]["activity-log.json"]["days"]["2026-11-27"]["work_seconds"], 123)
        self.assertEqual(payload["data"]["runtime-state.json"]["work_remaining"], 17)

    def test_metadata_from_old_destination_is_discarded(self):
        from unittest.mock import Mock
        original = wg.Settings(google_drive_backup_folder_uri="old", google_drive_backup_frequency="daily")
        current = wg.Settings(google_drive_backup_folder_uri="new", google_drive_backup_frequency="daily")
        app = make_app(_gtk_thread_id=threading.get_ident())
        app._update_persisted_backup_settings = Mock()
        with patch.object(wg.Settings, "load", return_value=current):
            app._queue_backup_metadata(original, {"google_drive_backup_last_error": "stale",
                                                  "local_backup_last_error": "local"})
        app._update_persisted_backup_settings.assert_called_once_with(local_backup_last_error="local")



class HistoricalPolicyTests(unittest.TestCase):
    def test_closed_day_keeps_original_credit_and_calendar(self):
        from test_workbreak_guard import set_day
        app = make_app()
        day = dt.date(2024, 1, 8)
        stats = set_day(app, day, day_closed=True, regular_target_at_close=True,
                        work_seconds=7200, credited_break_seconds=1200,
                        regular_break_eligible_seconds=1200,
                        regular_pause_credit_minutes_snapshot=10,
                        daily_pause_extra_credit_minutes_snapshot=20,
                        balance_delta_seconds=-20400)
        app.settings.active_days = [1, 2, 3, 4]
        app.settings.regular_pause_credit_minutes = 0
        app.settings.daily_pause_extra_credit_minutes = 0
        self.assertTrue(app.day_has_regular_target(day))
        self.assertFalse(app._is_special_workday(day, stats))
        self.assertEqual(app.credited_break_for_day_seconds(day, stats), 1200)
        self.assertFalse(app._sync_special_workday_flag(day, stats))
        self.assertEqual(stats["balance_delta_seconds"], -20400)

    def test_legacy_closed_day_does_not_invent_old_credit_rates(self):
        from test_workbreak_guard import set_day
        app = make_app()
        day = dt.date(2024, 1, 8)
        stats = set_day(app, day, day_closed=True, work_seconds=7200, credited_break_seconds=1200)
        app.settings.regular_pause_credit_minutes = 0
        app.settings.daily_pause_extra_credit_minutes = 0
        self.assertEqual(app.credited_break_for_day_seconds(day, stats), 1200)

    def test_json_clone_is_equal_and_independent_at_all_levels(self):
        source = {"days": [{"activities": [{"project": "a", "seconds": 1, "closed": False, "note": None}]}]}
        snapshot = wg.clone_json_tree(source)
        self.assertEqual(snapshot, source)
        source["days"][0]["activities"][0]["seconds"] = 9
        source["days"].append({})
        self.assertEqual(snapshot["days"][0]["activities"][0]["seconds"], 1)
        self.assertEqual(len(snapshot["days"]), 1)



class RuntimeIOTests(unittest.TestCase):
    def test_identical_committed_runtime_skips_periodic_disk_write(self):
        from unittest.mock import Mock
        app = make_app(_runtime_write_lock=threading.Lock(), _runtime_write_busy=False,
                       _runtime_write_generation=1, runtime_save_counter=4,
                       _last_committed_runtime={"phase": "work", "work_remaining": 42})
        # make_app replaces runtime methods for other tests; invoke the real one.
        app._runtime_state_payload = Mock(return_value={"phase": "work", "work_remaining": 42,
                                                       "saved_at": "new timestamp"})
        app._queue_runtime_state_write = Mock()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "runtime.json"
            path.write_text("{}")
            with patch.object(wg, "RUNTIME_STATE_FILE", path):
                wg.WorkBreakApp._save_runtime_state(app)
                app._queue_runtime_state_write.assert_not_called()
                app.runtime_save_counter = 4
                app._runtime_state_payload.return_value["work_remaining"] = 41
                wg.WorkBreakApp._save_runtime_state(app)
                app._queue_runtime_state_write.assert_called_once()

    def test_custom_holiday_is_not_regular_target(self):
        app = make_app()
        day = dt.date(2026, 11, 27)
        app.settings.custom_holidays = [day.isoformat()]
        self.assertFalse(app.day_has_regular_target(day))

    def test_settlement_before_activation_is_skipped(self):
        app = make_app()
        app.activity_log["balance_enabled_from"] = "2026-11-15"
        app.activity_log["balance_settlements"] = {}
        app.settings.extra_closure_day = 1
        app.settings.extra_closure_weekday = 0
        app._ensure_due_balance_settlements(dt.date(2026, 12, 10))
        self.assertNotIn("2026-11", app.activity_log["balance_settlements"])
        self.assertIn("2026-12", app.activity_log["balance_settlements"])

    def test_invalid_settlement_does_not_break_balance(self):
        app = make_app()
        app.activity_log["balance_settlements"] = {
            "bad": {"closure_date": "2026-11-01", "closed_extra_seconds": "invalid"},
            "valid": {"closure_date": "2026-11-02", "closed_extra_seconds": 120}}
        self.assertEqual(app._settled_balance_seconds_through(dt.date(2026, 11, 27)), 120)



class InstanceLockTests(unittest.TestCase):
    def test_second_process_cannot_acquire_lock_and_can_after_release(self):
        import os
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            lock = root / "instance.lock"
            probe = ("import fcntl, os, sys; "
                     "fd=os.open(sys.argv[1], os.O_RDWR); "
                     "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)")
            with patch.multiple(wg, CONFIG_DIR=root, INSTANCE_LOCK_FILE=lock):
                fd = wg.acquire_instance_lock()
                self.assertIsNotNone(fd)
                try:
                    self.assertIsNone(wg.acquire_instance_lock())
                    result = subprocess.run([sys.executable, "-c", probe, str(lock)],
                                            capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(lock.stat().st_mode & 0o777, 0o600)
                finally:
                    os.close(fd)
                result = subprocess.run([sys.executable, "-c", probe, str(lock)],
                                        capture_output=True)
                self.assertEqual(result.returncode, 0)

    def test_restart_inherits_existing_lock(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(wg, CONFIG_DIR=root, INSTANCE_LOCK_FILE=root/"instance.lock"):
                fd = wg.acquire_instance_lock()
                try:
                    os.set_inheritable(fd, True)
                    with patch.dict(os.environ, {"WBG_RESTART_LOCK_FD": str(fd)}):
                        self.assertEqual(wg.acquire_instance_lock(), fd)
                        self.assertFalse(os.get_inheritable(fd))
                        self.assertIsNone(wg.acquire_instance_lock())
                finally:
                    os.close(fd)



class SlackSuspendTests(unittest.TestCase):
    def test_audio_failure_preserves_frozen_accounting_and_restarts_retention(self):
        app = make_app(slack_call_stream_present=False,
                       slack_call_end_missing_since=10.0,
                       slack_call_end_missing_wall_at=dt.datetime(2026, 11, 27, 10),
                       slack_call_tracking_active=True)
        app.settings.slack_call_tracking_enabled = True
        with patch.object(wg.time, "monotonic", return_value=100.0):
            app._apply_slack_call_detection(False, "Rilevamento non riuscito: timeout")
        self.assertEqual(app.slack_call_end_missing_since, 100.0)
        self.assertEqual(app.slack_call_end_missing_wall_at, dt.datetime(2026, 11, 27, 10))
        self.assertTrue(app.slack_call_tracking_active)

    def test_sleep_does_not_consume_call_presence_confirmation_time(self):
        from unittest.mock import Mock
        app = make_app(_restored_data_pending_restart=False,
                       slack_call_end_missing_since=None,
                       call_presence_prompt_at=dt.datetime(2026, 11, 27, 9, 55))
        app._checkpoint_before_sleep = Mock()
        app._acquire_sleep_inhibitor = Mock()
        signal = lambda sleeping: app._on_prepare_for_sleep(
            None, None, None, None, None, wg.GLib.Variant("(b)", (sleeping,)))
        # Preserve real datetime class for other code; fake only the start timestamp.
        signal(True)
        app._sleep_started_wall = dt.datetime.now() - dt.timedelta(hours=2)
        signal(False)
        self.assertAlmostEqual((app.call_presence_prompt_at -
                                dt.datetime(2026, 11, 27, 9, 55)).total_seconds(),
                               7200, delta=1)



class MonthlySettlementTests(unittest.TestCase):
    def test_monthly_payout_and_deficit_are_not_counted_twice(self):
        from test_workbreak_guard import set_day
        app = make_app()
        app.activity_log["balance_enabled_from"] = "2026-08-01"
        app.settings.extra_closure_day = 1
        app.settings.extra_closure_weekday = 0
        positive = set_day(app, dt.date(2026, 8, 28), day_closed=True,
                           balance_delta_seconds=3600)
        set_day(app, dt.date(2026, 9, 8), day_closed=True, balance_delta_seconds=-1800)
        app._ensure_due_balance_settlements(dt.date(2026, 10, 6))
        self.assertEqual(app.closed_balance_extra_seconds(2026, 9), 3600)
        self.assertEqual(app.closed_balance_extra_seconds(2026, 10), 0)
        self.assertEqual(app.active_time_balance_seconds(dt.date(2026, 10, 6)), -1800)
        app._ensure_due_balance_settlements(dt.date(2026, 10, 6))
        self.assertEqual(app.active_time_balance_seconds(dt.date(2026, 10, 6)), -1800)
        # A historical correction changes the current balance, not past payouts.
        positive["balance_delta_seconds"] = 4200
        self.assertEqual(app.closed_balance_extra_seconds(2026, 9), 3600)
        self.assertEqual(app.active_time_balance_seconds(dt.date(2026, 10, 6)), -1200)


class AudioHelperIntegrationTests(unittest.TestCase):
    def test_real_subprocess_detects_slack_and_rejects_malformed_output(self):
        import os
        app = make_app()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pactl = root / "pactl"
            pw_dump = root / "pw-dump"
            def executable(path, payload):
                path.write_text("#!/usr/bin/python3\nprint(" + repr(json.dumps(payload)) + ")\n")
                path.chmod(0o700)
            executable(pactl, [{"properties": {"application.name": "Slack"}}])
            executable(pw_dump, [])
            with patch.object(wg.shutil, "which", side_effect=lambda name: str(root/name)):
                detected, detail = app._detect_slack_microphone_stream()
                self.assertTrue(detected, detail)
                executable(pactl, {"malformed": True})
                executable(pw_dump, [{"info": {"props": {"media.class": "Stream/Input/Audio",
                                                          "application.name": "Slack"}}}])
                detected, detail = app._detect_slack_microphone_stream()
                self.assertTrue(detected, detail)
                executable(pw_dump, {"malformed": True})
                detected, detail = app._detect_slack_microphone_stream()
                self.assertFalse(detected)
                self.assertTrue(detail.startswith("Rilevamento non riuscito:"), detail)


class BackupPeriodTests(unittest.TestCase):
    def test_schedule_key_uses_captured_date_and_settings(self):
        app = make_app()
        original = wg.Settings(google_drive_backup_frequency="monthly")
        with patch.object(wg.Settings, "load", side_effect=AssertionError("must not reread settings")):
            self.assertEqual(app._current_backup_schedule_key(dt.datetime(2026, 11, 30, 23, 59), original),
                             "monthly:2026-11")



class DetailedArchiveTests(unittest.TestCase):
    def test_old_detail_roundtrip_and_edit_preserve_balance(self):
        from test_workbreak_guard import set_day
        import io
        app = make_app()
        first = dt.date(2022, 1, 3)
        app.activity_log["balance_enabled_from"] = first.isoformat()
        stats = set_day(app, first, day_closed=True, regular_target_at_close=True,
                        daily_target_seconds=28800, work_seconds=32400,
                        balance_delta_seconds=3600,
                        activity_totals=[{"text": "Archived task", "project": "A",
                                          "work_seconds": 32400, "extra_seconds": 3600}],
                        activities=[{"text": "Archived task", "project": "A"}] * 501)
        expected = wg.clone_json_tree(stats)
        for i in range(1, 731):
            set_day(app, first + dt.timedelta(days=i), day_closed=True, balance_delta_seconds=0)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(wg, "CONFIG_DIR", root):
                app._prune_activity_log_for_save()
                self.assertEqual(len(app.activity_log["days"]), 730)
                self.assertEqual(app._history_day_stats(first), expected)
                self.assertIn(first.isoformat(), app._history_day_keys())
                self.assertEqual(app.month_extra_seconds(2022, 1), 3600)
                self.assertEqual(app.active_time_balance_seconds(first), 3600)
                self.assertNotIn(first.isoformat(), app.activity_log["days"])
                payload = {"backup_format": "workbreak-guard-portable-json", "schema_version": 1,
                           "data": {"settings.json": {}, "activity-log.json": app._activity_log_snapshot(),
                                    "runtime-state.json": None}}
                buffer = io.StringIO()
                wg.dump_portable_backup(payload, buffer)
                portable = json.loads(buffer.getvalue())
                wg.WorkBreakApp._validate_backup_payload(portable)
                data = portable["data"]["activity-log.json"]
                self.assertEqual(data["archived_days"][first.isoformat()], expected)
                self.assertNotIn("archived_day_index", data)
                with tempfile.TemporaryDirectory() as restored:
                    with patch.object(wg, "CONFIG_DIR", Path(restored)):
                        restored_log = wg.materialize_activity_archive(data)
                        self.assertEqual(wg.load_archived_day(restored_log["archived_day_index"][first.isoformat()]), expected)
                reopened = app._stats_for(first)
                self.assertEqual(reopened["work_seconds"], 32400)
                self.assertNotIn(first.isoformat(), app.activity_log["archived_day_index"])
                reopened["work_seconds"] += 600
                reopened["balance_delta_seconds"] += 600
                app._prune_activity_log_for_save()
                self.assertEqual(app._history_day_stats(first)["work_seconds"], 33000)
                self.assertEqual(app.active_time_balance_seconds(first), 4200)

    def test_failed_archive_write_leaves_original_details(self):
        from test_workbreak_guard import set_day
        app = make_app()
        first = dt.date(2022, 1, 3)
        for i in range(731):
            set_day(app, first + dt.timedelta(days=i), day_closed=True, balance_delta_seconds=10)
        with patch.object(wg, "store_archived_day", side_effect=OSError("disk full")):
            app._prune_activity_log_for_save()
        self.assertEqual(len(app.activity_log["days"]), 731)
        self.assertNotIn(first.isoformat(), app.activity_log.get("archived_day_index", {}))

    def test_archive_integrity_and_identifier_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(wg, "CONFIG_DIR", Path(folder)):
                digest = wg.store_archived_day({"work_seconds": 42})
                wg.archived_day_path(digest).write_text('{"work_seconds":0}')
                with self.assertRaises(ValueError):
                    wg.load_archived_day(digest)
                self.assertEqual(wg.store_archived_day({"work_seconds": 42}), digest)
                self.assertEqual(wg.load_archived_day(digest)["work_seconds"], 42)
                with self.assertRaises(ValueError):
                    wg.archived_day_path("../settings")



    def test_duplicate_portable_archive_day_is_rejected(self):
        day = "2022-01-03"
        activity = {"days": {day: {"work_seconds": 1}},
                    "archived_days": {day: {"work_seconds": 2}}}
        payload = {"backup_format": "workbreak-guard-portable-json",
                   "schema_version": 1, "data": {"settings.json": {},
                   "activity-log.json": activity, "runtime-state.json": None}}
        with self.assertRaises(ValueError):
            wg.WorkBreakApp._validate_backup_payload(payload)
        with self.assertRaises(ValueError):
            wg.materialize_activity_archive(activity)

    def test_archive_backup_reads_one_day_at_a_time(self):
        import io
        from unittest.mock import Mock
        app = make_app()
        first = dt.date(2020, 1, 1)
        index = {(first + dt.timedelta(days=i)).isoformat(): f"{i:064x}" for i in range(2000)}
        app.activity_log["archived_day_index"] = index
        snapshot = app._activity_log_snapshot()
        self.assertEqual(len(snapshot["days"]), 0)
        self.assertEqual(len(snapshot["archived_day_index"]), 2000)
        # A bounded archive reader: each entry is emitted before the next read.
        class CountingStream:
            def __init__(self):
                self.count = 0
            def write(self, text):
                self.count += len(text)
        stream = CountingStream()
        sizes = []
        def load(digest):
            sizes.append(stream.count)
            return {"work_seconds": 10, "activities": [{"text": "task"}] * 100}
        with patch.object(wg, "load_archived_day", side_effect=load):
            wg.dump_portable_backup({"data": {"activity-log.json": snapshot}}, stream)
        self.assertEqual(len(sizes), 2000)
        self.assertTrue(all(a < b for a, b in zip(sizes, sizes[1:])))
        self.assertEqual(len(app.activity_log["days"]), 0)



class StreamingImportTests(unittest.TestCase):
    def test_import_handles_chunk_boundaries_and_stages_only_archive(self):
        import io
        source = {"backup_format": "workbreak-guard-portable-json", "schema_version": 1,
                  "data": {"settings.json": {"work_minutes": 37},
                           "activity-log.json": {"days": {}, "archived_days": {
                               "2020-01-01": {"work_seconds": 3600, "activities": [
                                   {"text": "Caffè \\" + chr(34), "seconds": 1.25e-7}]}}},
                           "runtime-state.json": None}}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(wg, "CONFIG_DIR", root):
                for size in (1, 3, 7, 64):
                    reader = wg.BackupJSONReader(io.StringIO(json.dumps(source, ensure_ascii=False)), size)
                    payload = wg.StagedBackup(reader.object())
                    self.assertFalse(reader.peek())
                    wg.WorkBreakApp._validate_backup_payload(payload)
                    log = payload["data"]["activity-log.json"]
                    self.assertNotIn("archived_days", log)
                    self.assertEqual(wg.load_archived_day(log["archived_day_index"]["2020-01-01"]),
                                     source["data"]["activity-log.json"]["archived_days"]["2020-01-01"])

    def test_stream_rejects_duplicate_keys_local_references_and_trailing_data(self):
        import io
        samples = ['{"data":{"activity-log.json":{"archived_day_index":{"2020-01-01":"invalid"}}}}',
                   '{"data":{"data":1,"data":2}}', '{"data":{"x":1,}}',
                   '{"data":{"x":1e}}']
        for raw in samples:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                wg.BackupJSONReader(io.StringIO(raw), 3).object()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"backup.json"
            path.write_text("{} {}")
            with self.assertRaises(ValueError):
                wg.read_portable_backup(path)

    def test_staged_restore_journal_references_verified_objects(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(wg, CONFIG_DIR=root, CONFIG_FILE=root/"settings.json",
                                ACTIVITY_LOG_FILE=root/"activity-log.json",
                                RUNTIME_STATE_FILE=root/"runtime-state.json",
                                RESTORE_JOURNAL_FILE=root/"restore-pending.json"):
                path = root/"portable.json"
                wg.write_private_json(path, {"backup_format": "workbreak-guard-portable-json",
                    "schema_version": 1, "data": {"settings.json": {}, "runtime-state.json": None,
                    "activity-log.json": {"days": {}, "archived_days": {"2020-01-01": {"work_seconds": 77}}}}})
                staged = wg.read_portable_backup(path)
                wg.write_private_json(wg.RESTORE_JOURNAL_FILE, staged["data"])
                self.assertTrue(wg.recover_pending_restore())
                log = json.loads(wg.ACTIVITY_LOG_FILE.read_text())
                self.assertEqual(wg.load_archived_day(log["archived_day_index"]["2020-01-01"])["work_seconds"], 77)



    def test_empty_legacy_index_is_accepted_but_not_exported(self):
        import io
        payload = {"backup_format": "workbreak-guard-portable-json", "schema_version": 1,
                   "data": {"settings.json": {}, "runtime-state.json": None,
                            "activity-log.json": {"days": {}, "archived_day_index": {}}}}
        reader = wg.BackupJSONReader(io.StringIO(json.dumps(payload)), 3)
        staged = wg.StagedBackup(reader.object())
        self.assertNotIn("archived_day_index", staged["data"]["activity-log.json"])
        wg.WorkBreakApp._validate_backup_payload(staged)
        buffer = io.StringIO()
        wg.dump_portable_backup(payload, buffer)
        self.assertNotIn("archived_day_index", json.loads(buffer.getvalue())["data"]["activity-log.json"])


class ArchiveMaintenanceTests(unittest.TestCase):
    def test_cleanup_is_explicit_age_gated_and_keeps_references(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(wg, CONFIG_DIR=root, ACTIVITY_LOG_FILE=root/"activity-log.json",
                                RESTORE_JOURNAL_FILE=root/"restore-pending.json"):
                kept = wg.store_archived_day({"work_seconds": 1})
                old = wg.store_archived_day({"work_seconds": 2})
                recent = wg.store_archived_day({"work_seconds": 3})
                for digest in (kept, old):
                    os.utime(wg.archived_day_path(digest), (1, 1))
                wg.write_private_json(wg.ACTIVITY_LOG_FILE, {"days": {},
                    "archived_day_index": {"2020-01-01": kept}})
                self.assertEqual(wg.archive_space_status()["eligible"], 1)
                self.assertTrue(wg.archived_day_path(old).exists())
                wg.write_private_json(wg.RESTORE_JOURNAL_FILE, {})
                with self.assertRaises(RuntimeError):
                    wg.archive_space_status(cleanup=True)
                wg.RESTORE_JOURNAL_FILE.unlink()
                self.assertEqual(wg.archive_space_status(cleanup=True)["removed"], 1)
                self.assertTrue(wg.archived_day_path(kept).exists())
                self.assertTrue(wg.archived_day_path(recent).exists())
                self.assertFalse(wg.archived_day_path(old).exists())



    def test_quarantined_history_blocks_cleanup(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(wg, CONFIG_DIR=root, ACTIVITY_LOG_FILE=root/"activity-log.json",
                                RESTORE_JOURNAL_FILE=root/"restore-pending.json"):
                digest = wg.store_archived_day({"work_seconds": 42})
                os.utime(wg.archived_day_path(digest), (1, 1))
                wg.write_private_json(wg.ACTIVITY_LOG_FILE, {"days": {}})
                (root/"activity-log.json.broken.1.json").write_text("unreadable")
                self.assertEqual(wg.archive_space_status()["quarantined_logs"], 1)
                with self.assertRaises(RuntimeError):
                    wg.archive_space_status(cleanup=True)
                self.assertTrue(wg.archived_day_path(digest).exists())


if __name__ == "__main__":
    unittest.main()
