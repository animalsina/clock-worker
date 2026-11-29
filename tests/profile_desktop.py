"""Profile the actual app with isolated representative history and local backups."""
import datetime as dt
import json
import os
import resource
import time
from pathlib import Path

from test_workbreak_guard import make_app  # adds repository root to sys.path
import workbreak_guard as wg


def io_counters():
    return {key: int(value) for key, value in
            (line.split(":") for line in Path("/proc/self/io").read_text().splitlines())}


def rss():
    return next(int(line.split()[1]) for line in Path("/proc/self/status").read_text().splitlines()
                if line.startswith("VmRSS:"))


def main():
    assert wg.Gtk.init_check()[0], "GTK display unavailable"
    assert "Wayland" in type(wg.Gdk.Display.get_default()).__name__
    backup_dir = wg.CONFIG_DIR / "profile-backups"
    settings = wg.Settings(enabled=False, slack_call_tracking_enabled=False,
                           audio_enabled=False, local_backup_enabled=True,
                           local_backup_folder=str(backup_dir),
                           google_drive_backup_frequency="off")
    settings.save()
    today = dt.date.today()
    long_run = os.environ.get("WBG_SOAK") == "1"
    history_days = 1095 if long_run else 365
    active_seconds = 3600 if long_run else 180
    backup_times = list(range(60, 3630, 60)) if long_run else [45, 75, 105, 135, 165, 195]
    history = {"schema_version": 6, "days": {}, "projects": {},
               "balance_enabled_from": (today - dt.timedelta(days=history_days)).isoformat(),
               "balance_settlements": {}}
    for index in range(1, history_days + 1):
        day = today - dt.timedelta(days=index)
        totals = [{"text": f"Task {i}", "project": f"Project {i % 10}",
                   "work_seconds": 720, "extra_seconds": 0, "last_used": day.isoformat()}
                  for i in range(40)]
        history["days"][day.isoformat()] = {
            "day_closed": True, "balance_delta_seconds": 0,
            "regular_target_at_close": True, "work_seconds": 28800,
            "break_seconds": 3600, "credited_break_seconds": 0,
            "activity_totals": totals,
            "activities": [{"text": item["text"], "project": item["project"],
                            "time": day.isoformat()} for item in totals],
        }
    wg.write_private_json(wg.ACTIVITY_LOG_FILE, history)
    del history
    app = wg.WorkBreakApp()
    results = {"history_days": history_days, "history_activity_totals": history_days * 40,
               "backup_results": [], "rss_samples_kib": []}
    start_wall = time.monotonic()
    start_cpu = time.process_time()
    start_io = io_counters()
    start_rss = rss()

    def sample():
        wall = time.monotonic() - start_wall
        cpu = time.process_time() - start_cpu
        io = io_counters()
        return {"wall_seconds": round(wall, 3), "cpu_percent_one_core": round(cpu / wall * 100, 3),
                "rss_kib": rss(), "rss_start_kib": start_rss,
                "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "write_bytes": io["write_bytes"] - start_io["write_bytes"],
                "syscw": io["syscw"] - start_io["syscw"]}

    def start_active():
        nonlocal start_wall, start_cpu, start_io, start_rss
        results["idle"] = sample()
        app.settings.enabled = True
        app.current_session = "morning"
        app.current_session_date = today
        app.manual_schedule_override = True
        app.manual_open_ended_work = True
        app.work_remaining = 3600
        app.current_project = "Benchmark"
        app.current_activity = "Synthetic"
        start_wall = time.monotonic()
        start_cpu = time.process_time()
        start_io = io_counters()
        start_rss = rss()
        return False

    def backup():
        started = app.backup_data_async(manual=True, targets={"local"},
            on_complete=lambda ok, message: results["backup_results"].append(ok))
        if not started:
            results["backup_results"].append(False)
        return False

    def sample_rss():
        results["rss_samples_kib"].append(rss())
        return True

    def finish():
        results["active"] = sample()
        results["recorded_work_seconds"] = app.activity_log["days"].get(today.isoformat(), {}).get("work_seconds", 0)
        app.quit()
        return False

    wg.GLib.timeout_add_seconds(30, start_active)
    for second in backup_times:
        wg.GLib.timeout_add_seconds(second, backup)
    wg.GLib.timeout_add_seconds(10, sample_rss)
    wg.GLib.timeout_add_seconds(30 + active_seconds, finish)
    app.run()
    tolerance = 30 if long_run else 5
    assert abs(results["recorded_work_seconds"] - active_seconds) <= tolerance, results
    assert results["backup_results"] == [True] * len(backup_times), results
    files = sorted(backup_dir.glob("*.json"))
    assert len(files) == len(backup_times), files
    for path in files:
        payload = app._validate_backup_payload(json.loads(path.read_text()))
        log = payload["data"]["activity-log.json"]
        assert len(log["days"]) + len(log.get("archived_days", {})) >= history_days
    results["backup_bytes"] = sum(path.stat().st_size for path in files)
    persisted = json.loads(wg.ACTIVITY_LOG_FILE.read_text())
    assert persisted["days"][today.isoformat()]["work_seconds"] == results["recorded_work_seconds"]
    print("DESKTOP_PROFILE " + json.dumps(results, sort_keys=True), flush=True)
    if long_run:
        samples = results["rss_samples_kib"][12:]
        assert samples and max(samples) - min(samples) <= 32768, "RSS variation after warmup exceeds 32 MiB"


if __name__ == "__main__":
    main()
