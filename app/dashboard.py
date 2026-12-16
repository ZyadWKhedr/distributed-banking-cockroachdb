"""Read-only cluster observability for the local banking demonstration."""
import csv
import io
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .database import pool_snapshot

router = APIRouter(tags=["dashboard"])
TABLES = ("accounts", "idempotency_keys", "transfers", "ledger_entries")
NODES = ("roach1", "roach2", "roach3")


def summarize_ranges(rows):
    unique = {r["range_id"]: r for r in rows}
    replicas, leases = Counter(), Counter()
    for r in unique.values():
        replicas.update(str(n) for n in set(r.get("replicas") or ()))
        if r.get("lease_holder"):
            leases[str(r["lease_holder"])] += 1
    return {"ranges": len(unique), "replicas_by_node": dict(replicas),
            "leaseholders_by_node": dict(leases),
            "under_replicated": sum(len(set(r.get("replicas") or ())) < 3 for r in unique.values()),
            "missing_leaseholders": sum(not r.get("lease_holder") for r in unique.values())}


def parse_haproxy(text):
    reader = csv.DictReader(io.StringIO(text.lstrip("# ")))
    by_name = {r["svname"]: r for r in reader if r.get("pxname") == "cockroach_sql" and r.get("svname") in NODES}
    return [{"name": n, "status": by_name[n].get("status", "UNKNOWN"),
             "sessions": int(by_name[n].get("scur") or 0),
             "total_sessions": int(by_name[n].get("stot") or 0)}
            if n in by_name else {"name": n, "status": "UNKNOWN", "sessions": None, "total_sessions": None}
            for n in NODES]


def proxy_snapshot():
    # Fixed server-side configuration; never accepts a URL from a request.
    url = os.getenv("DASHBOARD_HAPROXY_STATS", "http://localhost:8404/;csv")
    with urlopen(url, timeout=2) as response:
        return parse_haproxy(response.read(1_000_000).decode("utf-8"))


def database_snapshot(conn):
    gateway = conn.execute("SELECT crdb_internal.node_id() AS node").fetchone()["node"]
    layouts = {}
    for table in TABLES:
        rows = conn.execute(f"SHOW RANGES FROM TABLE {table}").fetchall()
        if not rows or "lease_holder" not in rows[0]:
            rows = conn.execute(f"SHOW RANGES FROM TABLE {table} WITH DETAILS").fetchall()
        if not rows or not {"range_id", "replicas", "lease_holder"} <= rows[0].keys():
            raise RuntimeError("Range metadata unavailable")
        layouts[table] = summarize_ranges(rows)
    # Group money by currency, never add different currencies together.
    audit = conn.execute("""
        WITH a AS (
            SELECT currency, count(*) AS accounts, sum(balance) AS balance
            FROM accounts GROUP BY currency
        ), l AS (
            SELECT a.currency,
                COALESCE(sum(e.amount) FILTER (WHERE e.entry_type = 'OPENING'), 0) AS opening,
                COALESCE(sum(e.amount) FILTER (WHERE e.entry_type = 'DEBIT'), 0) AS debits,
                COALESCE(sum(e.amount) FILTER (WHERE e.entry_type = 'CREDIT'), 0) AS credits
            FROM ledger_entries e JOIN accounts a ON a.account_id = e.account_id GROUP BY a.currency
        )
        SELECT a.*, COALESCE(l.opening,0) AS opening, COALESCE(l.debits,0) AS debits,
            COALESCE(l.credits,0) AS credits
        FROM a LEFT JOIN l ON a.currency=l.currency ORDER BY a.currency
    """).fetchall()
    for row in audit:
        row["transfer_ledger_balanced"] = row["debits"] == row["credits"]
        row["opening_reconciled"] = row["balance"] == row["opening"] + row["credits"] - row["debits"]
        for key in ("balance", "opening", "debits", "credits"):
            row[key] = str(row[key])
    transfers = conn.execute("SELECT count(*) AS n FROM transfers").fetchone()["n"]
    return {"gateway_node": gateway, "tables": layouts, "currencies": audit, "transfers": transfers}


@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
def dashboard():
    return HTMLResponse(Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store"})


@router.get("/dashboard/snapshot")
def snapshot(request: Request):
    result = {"sampled_at": datetime.now(timezone.utc).isoformat(),
              "pool": pool_snapshot(request.app.state.pool),
              "nodes": None, "database": None, "errors": {}}
    try:
        result["nodes"] = proxy_snapshot()
    except Exception:
        result["errors"]["haproxy"] = "HAProxy stats unavailable"
    try:
        with request.app.state.pool.connection(timeout=3) as conn:
            with conn.transaction():
                conn.execute("SET LOCAL statement_timeout = '3s'")
                result["database"] = database_snapshot(conn)
    except Exception:
        result["errors"]["database"] = "Database snapshot unavailable"
    return result
