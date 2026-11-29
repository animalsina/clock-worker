"""Measure actual app process on an isolated headless GTK/Wayland desktop."""
import datetime as dt
import json
import resource
import time

from test_workbreak_guard import make_app  # adds repository root to sys.path
import workbreak_guard as wg


def main():
    assert wg.Gtk.init_check()[0], "GTK display unavailable"
    assert "Wayland" in type(wg.Gdk.Display.get_default()).__name__
    settings = wg.Settings(enabled=False, slack_call_tracking_enabled=False,
                           audio_enabled=False, local_backup_enabled=False,
                           google_drive_backup_frequency="off")
    settings.save()
    app = wg.WorkBreakApp()
    results = {}
    start_wall = time.monotonic()
    start_cpu = time.process_time()

    def sample():
        wall = time.monotonic() - start_wall
        cpu = time.process_time() - start_cpu
        rss = next(int(line.split()[1]) for line in open("/proc/self/status")
                   if line.startswith("VmRSS:"))
        return {"wall_seconds": round(wall, 3), "cpu_percent_one_core": round(cpu / wall * 100, 3),
                "rss_kib": rss, "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}

    def start_active():
        nonlocal start_wall, start_cpu
        results["idle"] = sample()
        app.settings.enabled = True
        app.current_session = "morning"
        app.current_session_date = dt.date.today()
        app.manual_schedule_override = True
        app.manual_open_ended_work = True
        app.work_remaining = 3600
        app.current_project = "Benchmark"
        app.current_activity = "Synthetic"
        start_wall = time.monotonic()
        start_cpu = time.process_time()
        return False

    def finish():
        results["active"] = sample()
        results["recorded_work_seconds"] = app.activity_log["days"].get(
            dt.date.today().isoformat(), {}).get("work_seconds", 0)
        app.quit()
        return False

    wg.GLib.timeout_add_seconds(6, start_active)
    wg.GLib.timeout_add_seconds(14, finish)
    app.run()
    assert 5 <= results["recorded_work_seconds"] <= 11, results
    print("DESKTOP_PROFILE " + json.dumps(results, sort_keys=True))


if __name__ == "__main__":
    main()
