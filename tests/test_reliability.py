"""Regression tests for persistence and audio detection; no desktop required."""
import json
import os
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


if __name__ == "__main__":
    unittest.main()
