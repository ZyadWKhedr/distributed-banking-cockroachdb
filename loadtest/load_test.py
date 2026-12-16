"""Person 5: closed-loop load test with throughput, latency, error-rate and per-node utilisation.

Single run:
    python loadtest/load_test.py --api http://localhost:8000 --workers 16 --duration 30

Sweep several concurrency levels (builds a comparison table):
    python loadtest/load_test.py --sweep 4,8,16,32 --duration 20

Contention knob: fewer accounts => more hot rows => more 40001 retries
    python loadtest/load_test.py --accounts 5 --workers 32

Writes loadtest/results/load-<timestamp>.json and .md
"""
import argparse
import json
import random
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

import httpx

from common import (
    DEFAULT_CRDB_CONSOLES,
    DEFAULT_HAPROXY_STATS,
    latency_summary,
    make_account,
    new_client,
    AUTH_HEADERS,
    scrape_crdb,
    scrape_haproxy,
    status_breakdown,
)

RESULTS = Path(__file__).parent / "results"


class Monitor(threading.Thread):
    """Samples /health (which node served it), pool stats, HAProxy sessions and node metrics."""

    def __init__(self, api: str, consoles: dict[str, str], haproxy: str, interval: float = 1.0) -> None:
        super().__init__(daemon=True)
        self.api, self.consoles, self.haproxy, self.interval = api, consoles, haproxy, interval
        self.stop_event = threading.Event()
        self.gateway_hits: Counter[str] = Counter()
        self.pool_samples: list[dict] = []
        self.cpu_samples: dict[str, list[float]] = defaultdict(list)
        self.first_crdb: dict | None = None
        self.last_crdb: dict | None = None
        self.first_haproxy: dict | None = None
        self.last_haproxy: dict | None = None
        self.node_down_seen: set[str] = set()

    def run(self) -> None:
        client = httpx.Client(base_url=self.api, headers=AUTH_HEADERS, timeout=5)
        while not self.stop_event.is_set():
            try:
                self.gateway_hits[str(client.get("/health").json()["gateway_node"])] += 1
                self.pool_samples.append(client.get("/health/pool").json())
            except Exception:
                self.gateway_hits["unavailable"] += 1
            crdb = scrape_crdb(self.consoles)
            for node, metrics in crdb.items():
                if metrics is None:
                    self.node_down_seen.add(node)
                elif "sys_cpu_combined_percent_normalized" in metrics:
                    self.cpu_samples[node].append(metrics["sys_cpu_combined_percent_normalized"] * 100)
            proxy = scrape_haproxy(self.haproxy)
            if self.first_crdb is None:
                self.first_crdb, self.first_haproxy = crdb, proxy
            self.last_crdb, self.last_haproxy = crdb, proxy
            self.stop_event.wait(self.interval)

    def utilisation(self) -> dict:
        nodes: dict[str, dict] = {}
        for node in self.consoles:
            first = (self.first_crdb or {}).get(node)
            last = (self.last_crdb or {}).get(node)
            entry: dict = {}
            if first and last and "sql_query_count" in first and "sql_query_count" in last:
                entry["sql_queries_during_test"] = int(last["sql_query_count"] - first["sql_query_count"])
            if last and "sql_conns" in last:
                entry["open_sql_connections_at_end"] = int(last["sql_conns"])
            cpu = self.cpu_samples.get(node)
            if cpu:
                entry["cpu_avg_percent"] = round(sum(cpu) / len(cpu), 1)
                entry["cpu_max_percent"] = round(max(cpu), 1)
            if node in self.node_down_seen:
                entry["was_unreachable_during_test"] = True
            nodes[node] = entry
        proxy: dict = {}
        if self.first_haproxy and self.last_haproxy:
            for server, last in self.last_haproxy.items():
                first = self.first_haproxy.get(server, {"sessions_total": 0})
                proxy[server] = {"new_sessions_during_test": last["sessions_total"] - first["sessions_total"], "status": last["status"]}
        return {"gateway_node_samples": dict(self.gateway_hits), "crdb_nodes": nodes, "haproxy": proxy}


def prepare_accounts(api: str, count: int, balance: str) -> list[str]:
    client = new_client(api)
    return [make_account(client, f"load-{uuid.uuid4().hex[:8]}", balance) for _ in range(count)]


def run_once(api: str, workers: int, duration: float, account_ids: list[str], mix: tuple[int, int, int], consoles: dict, haproxy: str) -> dict:
    transfer_w, read_w, ledger_w = mix
    client = new_client(api)
    totals_before = client.get("/audit/totals").json()
    monitor = Monitor(api, consoles, haproxy)
    monitor.start()

    samples: list[tuple[str, float, int | str, int, float]] = []  # (op, latency_ms, status, attempts, finished_at)
    lock = threading.Lock()
    started = time.perf_counter()
    stop_at = started + duration

    def worker() -> None:
        http = new_client(api)
        local: list[tuple[str, float, int | str, int, float]] = []
        while time.perf_counter() < stop_at:
            op = random.choices(["transfer", "read_account", "ledger"], weights=[transfer_w, read_w, ledger_w])[0]
            t0 = time.perf_counter()
            try:
                if op == "transfer":
                    src, dst = random.sample(account_ids, 2)
                    r = http.post(
                        "/transfers",
                        json={"from_account_id": src, "to_account_id": dst, "amount": f"{random.randint(1, 10)}.00"},
                        headers={"Idempotency-Key": str(uuid.uuid4())},
                    )
                elif op == "read_account":
                    r = http.get(f"/accounts/{random.choice(account_ids)}")
                else:
                    r = http.get(f"/accounts/{random.choice(account_ids)}/ledger", params={"limit": 20})
                status: int | str = r.status_code
                attempts = int(r.headers.get("X-Transaction-Attempts", "1"))
            except httpx.HTTPError as error:
                status, attempts = type(error).__name__, 0
            now = time.perf_counter()
            local.append((op, (now - t0) * 1000, status, attempts, now))
        with lock:
            samples.extend(local)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.perf_counter() - started
    monitor.stop_event.set()
    monitor.join(timeout=5)

    totals_after = client.get("/audit/totals").json()
    ok_samples = [s for s in samples if s[2] in (200, 201)]
    business_rejections = [s for s in samples if s[2] == 422]  # insufficient funds etc. - expected, not an error
    errors = [s for s in samples if s[2] not in (200, 201, 422)]
    by_op: dict[str, dict] = {}
    for op in ("transfer", "read_account", "ledger"):
        lat = [s[1] for s in samples if s[0] == op and s[2] in (200, 201)]
        if lat:
            by_op[op] = latency_summary(lat)
    attempt_values = [s[3] for s in samples if s[0] == "transfer" and s[3] > 0]
    per_second: Counter[int] = Counter(int(s[4] - started) for s in ok_samples)

    return {
        "config": {"workers": workers, "duration_s": duration, "accounts": len(account_ids), "mix_transfer_read_ledger": list(mix)},
        "requests_total": len(samples),
        "requests_ok": len(ok_samples),
        "business_rejections_422": len(business_rejections),
        "errors": len(errors),
        "error_rate_percent": round(100 * len(errors) / max(1, len(samples)), 3),
        "status_codes": status_breakdown([s[2] for s in samples]),
        "throughput_rps": round(len(samples) / elapsed, 1),
        "peak_rps_in_one_second": max(per_second.values(), default=0),
        "latency_all_ok": latency_summary([s[1] for s in ok_samples]),
        "latency_by_operation": by_op,
        "transfer_retries": {
            "requests_needing_retry": sum(a > 1 for a in attempt_values),
            "retry_percent": round(100 * sum(a > 1 for a in attempt_values) / max(1, len(attempt_values)), 2),
            "max_attempts": max(attempt_values, default=0),
            "attempt_histogram": dict(sorted(Counter(attempt_values).items())),
        },
        "node_utilisation": monitor.utilisation(),
        "pool_peak": {
            "pool_size_max": max((p.get("pool_size", 0) for p in monitor.pool_samples), default=0),
            "requests_waiting_max": max((p.get("requests_waiting", 0) for p in monitor.pool_samples), default=0),
        },
        "money_conserved": Decimal(totals_before["total_balance"]) == Decimal(totals_after["total_balance"]) or "n/a (other accounts changed)",
        "debits_equal_credits": Decimal(totals_after["total_debits"]) == Decimal(totals_after["total_credits"]),
    }


def to_markdown(runs: list[dict]) -> str:
    lines = ["# Load test results", ""]
    lines += ["| Workers | Requests | Throughput (req/s) | p50 ms | p95 ms | p99 ms | Error % | Transfers retried % |", "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in runs:
        lat = r["latency_all_ok"]
        lines.append(
            f"| {r['config']['workers']} | {r['requests_total']} | {r['throughput_rps']} | {lat.get('p50_ms', '-')} | {lat.get('p95_ms', '-')} | "
            f"{lat.get('p99_ms', '-')} | {r['error_rate_percent']} | {r['transfer_retries']['retry_percent']} |"
        )
    for r in runs:
        lines += ["", f"## {r['config']['workers']} workers", ""]
        lines += [f"- Status codes: `{r['status_codes']}`", f"- Debits == credits after test: `{r['debits_equal_credits']}`"]
        lines += [f"- Attempt histogram (transfers): `{r['transfer_retries']['attempt_histogram']}`"]
        util = r["node_utilisation"]
        lines += [f"- Which node served `/health` samples: `{util['gateway_node_samples']}`"]
        for server, info in util["haproxy"].items():
            lines.append(f"- HAProxy `{server}`: {info['new_sessions_during_test']} new sessions ({info['status']})")
        for node, info in util["crdb_nodes"].items():
            lines.append(f"- CockroachDB `{node}`: `{info}`")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--sweep", help="comma-separated worker counts, e.g. 4,8,16,32 (overrides --workers)")
    ap.add_argument("--duration", type=float, default=30)
    ap.add_argument("--accounts", type=int, default=200, help="fewer accounts = more contention")
    ap.add_argument("--balance", default="100000.00")
    ap.add_argument("--mix", default="70,20,10", help="transfer,read_account,ledger weights")
    ap.add_argument("--haproxy", default=DEFAULT_HAPROXY_STATS)
    args = ap.parse_args()

    mix = tuple(int(x) for x in args.mix.split(","))
    levels = [int(x) for x in args.sweep.split(",")] if args.sweep else [args.workers]
    account_ids = prepare_accounts(args.api, args.accounts, args.balance)
    print(f"prepared {len(account_ids)} accounts")

    runs = []
    for workers in levels:
        print(f"\n--- {workers} workers for {args.duration:.0f}s ---")
        run = run_once(args.api, workers, args.duration, account_ids, mix, DEFAULT_CRDB_CONSOLES, args.haproxy)  # type: ignore[arg-type]
        runs.append(run)
        lat = run["latency_all_ok"]
        print(f"requests={run['requests_total']} throughput={run['throughput_rps']} req/s errors={run['error_rate_percent']}% "
              f"p50={lat.get('p50_ms')}ms p95={lat.get('p95_ms')}ms p99={lat.get('p99_ms')}ms retried={run['transfer_retries']['retry_percent']}%")
        print(f"node samples: {run['node_utilisation']['gateway_node_samples']}")

    RESULTS.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (RESULTS / f"load-{stamp}.json").write_text(json.dumps(runs, indent=2, default=str))
    (RESULTS / f"load-{stamp}.md").write_text(to_markdown(runs))
    print(f"\nSaved loadtest/results/load-{stamp}.json and .md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
