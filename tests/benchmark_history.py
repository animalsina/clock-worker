"""Reproducible synthetic history benchmark, not a desktop resource profile."""
import copy
import datetime as dt
import json
import resource
import statistics
import tempfile
import time
from pathlib import Path

from test_workbreak_guard import make_app
import workbreak_guard as wg


def measure(fn, iterations):
    samples = []
    cpu_start = time.process_time()
    for _ in range(iterations):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000)
    return {"median_ms": round(statistics.median(samples), 3),
            "max_ms": round(max(samples), 3),
            "cpu_ms_per_iteration": round((time.process_time() - cpu_start) * 1000 / iterations, 3)}


def main():
    app = make_app()
    first = dt.date(2024, 1, 1)
    for index in range(730):
        day = first + dt.timedelta(days=index)
        app.activity_log["days"][day.isoformat()] = {
            "day_closed": True, "balance_delta_seconds": index % 61 - 30,
            "work_seconds": 28800,
            "activities": [{"project": f"p{n % 10}", "activity": f"task-{n}",
                            "seconds": 120} for n in range(120)],
        }
    last = first + dt.timedelta(days=729)
    baseline = app.active_time_balance_seconds(last)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "checkpoint.json"
        snapshot = app._activity_log_snapshot()
        results = {
            "days": len(snapshot["days"]),
            "synthetic_activity_rows": 730 * 120,
            "balance_seconds": baseline,
            "snapshot": measure(app._activity_log_snapshot, 8),
            "deepcopy_reference": measure(lambda: copy.deepcopy(app.activity_log), 8),
            "balance_query": measure(lambda: app.active_time_balance_seconds(last), 100),
            "atomic_checkpoint": measure(lambda: wg.write_private_json(path, snapshot), 5),
            "checkpoint_bytes": path.stat().st_size,
            "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        }
        assert json.loads(path.read_text()) == snapshot
        assert app.active_time_balance_seconds(last) == baseline
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
