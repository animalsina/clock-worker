"""Real GTK application restart using exec, isolated from the user's data."""
import datetime as dt
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from test_workbreak_guard import make_app
import workbreak_guard as wg


def child():
    day = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    wg.Settings(enabled=False, audio_enabled=False, slack_call_tracking_enabled=False,
                google_drive_backup_frequency="off").save()
    wg.write_private_json(wg.ACTIVITY_LOG_FILE, {"days": {}})
    original = wg.WorkBreakApp
    class RestoreApp(original):
        def __init__(self):
            super().__init__()
            wg.GLib.idle_add(self.restore)
        def restore(self):
            payload = {"backup_format": "workbreak-guard-portable-json", "schema_version": 1,
                       "data": {"settings.json": {"enabled": False, "work_minutes": 37,
                                                  "slack_call_tracking_enabled": False, "audio_enabled": False},
                                "activity-log.json": {"schema_version": 6, "days": {
                                    day: {"work_seconds": 1234, "day_closed": True,
                                          "balance_delta_seconds": 0, "activity_totals": []}}},
                                "runtime-state.json": None}}
            self._apply_restored_backup(payload)
            (wg.CONFIG_DIR / "restore-test-marker").write_text(str(os.getpid()))
            self._restart_after_restore()
            return False
    wg.WorkBreakApp = RestoreApp
    return wg.main()


def parent():
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder)
        env = dict(os.environ, HOME=folder)
        config = home / ".config" / "workbreak-guard"
        with (home/"child.log").open("w+") as output:
            process = subprocess.Popen([sys.executable, __file__, "--child"], env=env,
                                       stdout=output, stderr=output)
            try:
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise AssertionError(f"child exited {process.returncode}")
                    marker = config/"restore-test-marker"
                    pid_path = config/"app.pid"
                    if (marker.exists() and not (config/"restore-pending.json").exists()
                            and pid_path.exists() and pid_path.read_text() == str(process.pid)):
                        break
                    time.sleep(0.15)
                else:
                    raise AssertionError("restart did not complete")
                assert marker.read_text() == str(process.pid)
                assert json.loads((config/"settings.json").read_text())["work_minutes"] == 37
                second = subprocess.run([sys.executable, str(Path(wg.__file__).resolve())],
                                        env=env, capture_output=True, timeout=10)
                assert second.returncode == 0 and b"gi" in second.stderr, second.stderr
                process.send_signal(signal.SIGTERM)
                assert process.wait(timeout=15) == 0
                assert not pid_path.exists()
                day = (dt.date.today() - dt.timedelta(days=7)).isoformat()
                assert json.loads((config/"activity-log.json").read_text())["days"][day]["work_seconds"] == 1234
                assert list((config/"restore-safety").glob("*.json"))
                print("RESTORE_RESTART: real exec, same PID, lock exclusion and clean SIGTERM passed")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                output.seek(0)
                print(output.read()[-6000:])


if __name__ == "__main__":
    if "--child" in sys.argv:
        raise SystemExit(child())
    parent()
