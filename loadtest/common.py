"""Shared helpers for the Person 5 concurrency and load tests (HTTP only, no DB driver needed)."""
import csv
import io
import math
import os
import re
import statistics
import threading
import uuid
from collections import Counter
from decimal import Decimal
from typing import Any

import httpx

# DB Console ports published by docker-compose.yml (roach1/2/3) and the HAProxy stats page.
DEFAULT_CRDB_CONSOLES = {"roach1": "http://localhost:8081", "roach2": "http://localhost:8082", "roach3": "http://localhost:8083"}
DEFAULT_HAPROXY_STATS = "http://localhost:8404"

# CockroachDB exposes Prometheus text at /_status/vars. These are the series we track per node.
CRDB_METRICS = ("sql_query_count", "sql_conns", "sys_cpu_combined_percent_normalized", "sql_txn_contended_count")


AUTH_HEADERS = {"X-API-Key": os.environ["BANK_API_KEY"]} if os.environ.get("BANK_API_KEY") else {}


def new_client(api: str, timeout: float = 30.0) -> httpx.Client:
    return httpx.Client(base_url=api, headers=AUTH_HEADERS, timeout=timeout, limits=httpx.Limits(max_connections=4, max_keepalive_connections=4))


_local = threading.local()


def thread_client(api: str) -> httpx.Client:
    """One reusable HTTP client per thread (avoids opening a socket per request)."""
    client = getattr(_local, "client", None)
    if client is None or getattr(_local, "api", None) != api:
        client = new_client(api)
        _local.client, _local.api = client, api
    return client


def make_account(client: httpx.Client, owner: str, balance: str = "1000.00") -> str:
    r = client.post("/accounts", json={"owner_name": owner, "opening_balance": balance})
    r.raise_for_status()
    return r.json()["account_id"]


def transfer(client: httpx.Client, src: str, dst: str, amount: str, key: str | None = None) -> httpx.Response:
    return client.post(
        "/transfers",
        json={"from_account_id": src, "to_account_id": dst, "amount": amount},
        headers={"Idempotency-Key": key or str(uuid.uuid4())},
    )


def balance_of(client: httpx.Client, account_id: str) -> Decimal:
    return Decimal(client.get(f"/accounts/{account_id}").json()["balance"])


def percentile(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile on an already sorted list (milliseconds in, milliseconds out)."""
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(pct / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def latency_summary(latencies_ms: list[float]) -> dict[str, float]:
    ordered = sorted(latencies_ms)
    if not ordered:
        return {"count": 0}
    return {
        "count": len(ordered),
        "mean_ms": round(statistics.fmean(ordered), 2),
        "p50_ms": round(percentile(ordered, 50), 2),
        "p90_ms": round(percentile(ordered, 90), 2),
        "p95_ms": round(percentile(ordered, 95), 2),
        "p99_ms": round(percentile(ordered, 99), 2),
        "max_ms": round(ordered[-1], 2),
    }


def parse_prometheus(text: str, wanted: tuple[str, ...] = CRDB_METRICS) -> dict[str, float]:
    """Pick the unlabelled-or-summed value of each wanted metric from Prometheus exposition text."""
    totals: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+([-+0-9.eE]+|NaN|\+Inf|-Inf)$", line)
        if not match or match.group(1) not in wanted:
            continue
        try:
            value = float(match.group(3))
        except ValueError:
            continue
        if math.isfinite(value):
            totals[match.group(1)] = totals.get(match.group(1), 0.0) + value
    return totals


def scrape_crdb(consoles: dict[str, str]) -> dict[str, dict[str, float] | None]:
    """Per-node metrics; a node that is down yields None (useful during failure tests)."""
    result: dict[str, dict[str, float] | None] = {}
    for node, base in consoles.items():
        try:
            r = httpx.get(f"{base}/_status/vars", timeout=3)
            result[node] = parse_prometheus(r.text) if r.status_code == 200 else None
        except httpx.HTTPError:
            result[node] = None
    return result


def parse_haproxy_csv(text: str) -> dict[str, dict[str, int]]:
    """Return {server: {"sessions_total": n, "current": n, "status": "UP"}} for the SQL backend."""
    rows = csv.DictReader(io.StringIO(text.lstrip("# ")))
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("pxname") == "cockroach_sql" and row.get("svname") not in ("FRONTEND", "BACKEND", None):
            out[row["svname"]] = {
                "sessions_total": int(row.get("stot") or 0),
                "current": int(row.get("scur") or 0),
                "status": row.get("status", ""),
            }
    return out


def scrape_haproxy(base: str) -> dict[str, dict[str, Any]] | None:
    try:
        r = httpx.get(f"{base}/;csv", timeout=3)
        return parse_haproxy_csv(r.text) if r.status_code == 200 else None
    except httpx.HTTPError:
        return None


def status_breakdown(statuses: list[int | str]) -> dict[str, int]:
    return dict(sorted(Counter(str(s) for s in statuses).items()))
