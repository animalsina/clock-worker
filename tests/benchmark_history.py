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



def measure_archive_streaming():
    """Compare real disk archive streaming to eager hydration on one runner."""
    import tracemalloc
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with patch.object(wg, "CONFIG_DIR", root):
            first = dt.date(2020, 1, 1)
            index = {}
            for i in range(200):
                key = (first + dt.timedelta(days=i)).isoformat()
                stats = {"work_seconds": 28800, "day_closed": True,
                         "activities": [{"text": f"Task {n}", "project": f"P{i % 10}",
                                         "time": key} for n in range(100)]}
                index[key] = wg.store_archived_day(stats)
            header = {"backup_format": "workbreak-guard-portable-json", "schema_version": 1}
            payload = {**header, "data": {"settings.json": {}, "runtime-state.json": None,
                                           "activity-log.json": {"days": {}, "archived_day_index": index}}}
            path = root / "stream.json"
            def peak(fn):
                tracemalloc.start()
                start = time.perf_counter()
                try:
                    fn()
                    return {"ms": round((time.perf_counter() - start) * 1000, 3),
                            "peak_python_bytes": tracemalloc.get_traced_memory()[1]}
                finally:
                    tracemalloc.stop()
            def stream():
                with path.open("w") as handle:
                    wg.dump_portable_backup(payload, handle)
            eager_path = root / "eager.json"
            def eager():
                materialized = {**header, "data": {"settings.json": {}, "runtime-state.json": None,
                    "activity-log.json": {"days": {},
                    "archived_days": {key: wg.load_archived_day(digest) for key, digest in index.items()}}}}
                with eager_path.open("w") as handle:
                    json.dump(materialized, handle, ensure_ascii=False, separators=(",", ":"))
            streamed = peak(stream)
            hydrated = peak(eager)
            assert json.loads(path.read_text()) == json.loads(eager_path.read_text())
            print("ARCHIVE_BENCHMARK " + json.dumps({
                "days": len(index), "events": 20000, "backup_bytes": path.stat().st_size,
                "streamed": streamed, "eager_reference": hydrated}, sort_keys=True))
            imports = {}
            indexes = {}
            for mode in ("streamed", "eager_reference"):
                target = root / mode
                target.mkdir()
                def import_archive():
                    if mode == "streamed":
                        restored = wg.read_portable_backup(path)
                        indexes[mode] = restored["data"]["activity-log.json"]["archived_day_index"]
                    else:
                        restored = wg.WorkBreakApp._validate_backup_payload(json.loads(path.read_text()))
                        restored_log = wg.materialize_activity_archive(restored["data"]["activity-log.json"])
                        indexes[mode] = restored_log["archived_day_index"]
                with patch.object(wg, "CONFIG_DIR", target):
                    imports[mode] = peak(import_archive)
            assert indexes["streamed"] == indexes["eager_reference"] == index
            print("ARCHIVE_IMPORT_BENCHMARK " + json.dumps(imports, sort_keys=True))



if __name__ == "__main__":
    main()
    measure_archive_streaming()
