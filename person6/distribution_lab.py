"""Range distribution experiment for CockroachDB v23.1.

Read-only inspection of the existing banking schema, plus a controlled experiment
in a NEW uniquely named database. No existing banking rows or schema are changed.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import math
import time
from uuid import UUID, uuid4

TABLES = ("accounts", "idempotency_keys", "transfers", "ledger_entries")
BOUNDARIES = tuple(str(UUID(int=i << 124)) for i in (2, 4, 6, 8, 10, 12, 14))


def summarize(rows):
    unique = {r["range_id"]: r for r in rows}
    leases = Counter()
    replicas = Counter()
    missing_lease = 0
    under_replicated = 0
    for row in unique.values():
        holder = row.get("lease_holder")
        nodes = set(row.get("replicas") or ())
        replicas.update(str(n) for n in nodes)
        if holder is None or holder == 0:
            missing_lease += 1
        else:
            leases[str(holder)] += 1
        under_replicated += len(nodes) < 3
    return {
        "ranges": len(unique),
        "leaseholders_by_node": dict(leases),
        "replicas_by_node": dict(replicas),
        "missing_leaseholders": missing_lease,
        "ranges_with_fewer_than_three_replicas": under_replicated,
    }


def snapshot(conn, qualified_table):
    # The default v23.1 legacy SHOW RANGES includes lease_holder. The newer
    # behavior requires WITH DETAILS. Do not change a global cluster setting.
    rows = conn.execute(f"SHOW RANGES FROM TABLE {qualified_table}").fetchall()
    if not rows or "lease_holder" not in rows[0]:
        rows = conn.execute(
            f"SHOW RANGES FROM TABLE {qualified_table} WITH DETAILS"
        ).fetchall()
    if not rows or not {"range_id", "lease_holder", "replicas"} <= rows[0].keys():
        raise RuntimeError(f"No usable range metadata for {qualified_table}")
    return {"summary": summarize(rows), "rows": rows}


def percentile(values, fraction):
    values = sorted(values)
    if not values:
        return None
    return round(values[min(len(values) - 1, max(0, math.ceil(
        fraction * len(values)) - 1))], 3)


def benchmark(connect, table, keys, workers):
    # Same UUID sequence, payload, number of operations and concurrency for
    # both layouts. Each logical insertion is one implicit SQL transaction.
    def worker(batch, connection, barrier):
        results = []
        barrier.wait(timeout=30)
        for key in batch:
            start = time.perf_counter()
            retries = 0
            error = None
            while True:
                try:
                    connection.execute(
                        f"INSERT INTO {table} (id, payload) VALUES (%s, %s)",
                        (key, "x" * 128),
                    )
                    break
                except Exception as exc:
                    # Retry only a certain transaction abort. An ambiguous
                    # network outcome is recorded rather than silently replayed.
                    if getattr(exc, "sqlstate", None) == "40001" and retries < 7:
                        retries += 1
                        time.sleep(min(0.1, 0.002 * 2 ** retries))
                        continue
                    error = getattr(exc, "sqlstate", None) or type(exc).__name__
                    break
            results.append((error, retries, 1000 * (time.perf_counter() - start)))
        return results

    from contextlib import ExitStack
    from threading import Barrier
    with ExitStack() as stack:
        connections = [stack.enter_context(connect()) for _ in range(workers)]
        barrier = Barrier(workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            start = time.perf_counter()
            futures = [
                pool.submit(worker, keys[i::workers], conn, barrier)
                for i, conn in enumerate(connections)
            ]
            samples = [sample for f in futures for sample in f.result()]
            elapsed = time.perf_counter() - start
    success = [lat for error, _, lat in samples if error is None]
    return {
        "attempted": len(samples),
        "acknowledged": len(success),
        "errors": dict(Counter(e for e, _, _ in samples if e is not None)),
        "serialization_retries": sum(n for _, n, _ in samples),
        "elapsed_seconds": round(elapsed, 3),
        "successful_inserts_per_second": round(len(success) / elapsed, 2),
        "p50_ms": percentile(success, 0.5),
        "p95_ms": percentile(success, 0.95),
        "p99_ms": percentile(success, 0.99),
    }


def wait_for_replicas(conn, table, min_ranges, seconds):
    deadline = time.monotonic() + seconds
    while True:
        observed = snapshot(conn, table)
        summary = observed["summary"]
        if (summary["ranges"] >= min_ranges
                and not summary["ranges_with_fewer_than_three_replicas"]
                and not summary["missing_leaseholders"]):
            return observed, True
        if time.monotonic() >= deadline:
            return observed, False
        time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default="postgresql://root@localhost:26257/defaultdb?sslmode=disable")
    parser.add_argument("--rows", type=int, default=2000)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--wait", type=int, default=60)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--benchmark", action="store_true",
                        help="Explicitly authorize creation of isolated experiment tables")
    parser.add_argument("--cleanup", action="store_true",
                        help="Drop ONLY the new experiment database after execution")
    args = parser.parse_args()
    if not 1 <= args.workers <= min(args.rows, 64) or not 1 <= args.rows <= 100000 or args.wait < 0:
        parser.error("Require 1–100000 rows, 1–64 workers (at most rows), and nonnegative wait")
    if args.evidence.exists():
        parser.error("Evidence file already exists; choose a new path")
    import psycopg
    from psycopg.rows import dict_row

    def connect():
        return psycopg.connect(args.dsn, autocommit=True, row_factory=dict_row,
                               connect_timeout=10, options="-c statement_timeout=30000")

    report = {"started_utc": datetime.now(timezone.utc).isoformat(),
              "config": {"rows": args.rows, "workers": args.workers, "seed": args.seed}}
    created = False
    db = "person6_distribution_" + uuid4().hex[:12]
    exit_code = 0
    try:
        with connect() as conn:
            report["version"] = conn.execute("SELECT version() AS version").fetchone()["version"]
            if "v23.1." not in report["version"]:
                raise RuntimeError("Expected CockroachDB v23.1")
            report["banking_layout"] = {
                t: snapshot(conn, f"banking_db.public.{t}") for t in TABLES
            }
            if args.benchmark:
                conn.execute(f"CREATE DATABASE {db}")
                created = True
                report["experiment_database"] = db
                conn.execute(f"ALTER DATABASE {db} CONFIGURE ZONE USING num_replicas = 3")
                names = {mode: f"{db}.public.{mode}_inserts" for mode in ("baseline", "split")}
                for name in names.values():
                    conn.execute(f"CREATE TABLE {name} (id UUID PRIMARY KEY, payload STRING NOT NULL)")
                split = names["split"]
                values = ", ".join(f"('{boundary}'::UUID)" for boundary in BOUNDARIES)
                conn.execute(f"ALTER TABLE {split} SPLIT AT VALUES {values}")
                conn.execute(f"ALTER TABLE {split} SCATTER")
                report["layouts_before"] = {}
                report["layout_ready"] = {}
                for mode, name in names.items():
                    observed, ready = wait_for_replicas(conn, name, 8 if mode == "split" else 1, args.wait)
                    report["layouts_before"][mode] = observed
                    report["layout_ready"][mode] = ready
                if not all(report["layout_ready"].values()):
                    raise RuntimeError("Requested split/replica layout did not become ready")
                rng = random.Random(args.seed)
                keys = [UUID(int=rng.getrandbits(128), version=4) for _ in range(args.rows)]
                if len(set(keys)) != len(keys):
                    raise RuntimeError("Duplicate benchmark UUID")
                report["benchmark"] = {}
                # Alternate which layout runs first by seed to reduce order bias
                # across independent runs; use both even and odd seeds.
                order = ("baseline", "split") if args.seed % 2 == 0 else ("split", "baseline")
                report["execution_order"] = order
                for mode in order:
                    name = names[mode]
                    metrics = benchmark(connect, name, keys, args.workers)
                    metrics["stored_rows"] = conn.execute(f"SELECT count(*) AS n FROM {name}").fetchone()["n"]
                    metrics["all_rows_verified"] = metrics["stored_rows"] == metrics["acknowledged"] == args.rows
                    metrics["layout_after"] = snapshot(conn, name)
                    report["benchmark"][mode] = metrics
                    if not metrics["all_rows_verified"] or metrics["errors"]:
                        exit_code = 1
                a, b = (report["benchmark"][m]["successful_inserts_per_second"] for m in ("baseline", "split"))
                report["throughput_change_percent"] = round((b / a - 1) * 100, 2) if a else None
                report["interpretation"] = (
                    "Measured rather than assumed: replica placement is not leaseholder balance; "
                    "SCATTER is best effort. A synthetic primary-key insert benchmark does not prove "
                    "an equivalent speedup for banking transactions. Repeat with alternating seeds."
                )
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        exit_code = 1
    finally:
        if created and args.cleanup:
            try:
                with connect() as conn:
                    conn.execute(f"DROP DATABASE {db} CASCADE")
                report["experiment_cleaned_up"] = True
            except Exception as exc:
                report["cleanup_error"] = str(exc)
                exit_code = 1
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        report["status"] = "PASS" if exit_code == 0 else "FAIL"
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        with args.evidence.open("x", encoding="utf-8") as out:
            json.dump(report, out, default=str, indent=2)
        print(f"{report['status']}: {args.evidence}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
