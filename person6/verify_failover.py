import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

NODES = ("roach1", "roach2", "roach3")
OPENING = Decimal("100.00")
AMOUNT = Decimal("1.25")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def docker(*args):
    return subprocess.check_output(
        ["docker", *args], text=True, stderr=subprocess.STDOUT, timeout=45
    ).strip()


def state(node):
    return docker("inspect", "--format", "{{.State.Running}}", node)


def request(api, path, *, body=None, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    data = None if body is None else json.dumps(body).encode()
    try:
        with urlopen(Request(api + path, data=data, headers=headers), timeout=12) as reply:
            return reply.status, json.load(reply), reply.headers
    except HTTPError as error:
        with error:
            return error.code, error.read().decode(errors="replace"), error.headers


def read(api, path):
    status, result, _ = request(api, path)
    require(status == 200, f"{path}: HTTP {status} {result}")
    return result


def transfer(api, body, key, phase, emit):
    deadline = time.monotonic() + 55
    while True:
        try:
            status, result, headers = request(api, "/transfers", body=body, key=key)
        except (URLError, TimeoutError, ConnectionError) as error:
            emit("transfer_transport_error", phase=phase, key=key, error=str(error))
        else:
            emit("transfer_response", phase=phase, key=key, status=status,
                 transfer_id=result.get("transfer_id") if status == 201 else None,
                 replay=headers.get("Idempotent-Replayed"),
                 transaction_attempts=headers.get("X-Transaction-Attempts"))
            if status == 201:
                return result, headers.get("Idempotent-Replayed")
            require(status in (502, 503, 504), f"Transfer rejected: HTTP {status} {result}")
        require(time.monotonic() < deadline, f"Transfer retry timeout in {phase}")
        time.sleep(1)


def verify(api, target, emit):
    initial = {node: state(node) for node in (*NODES, "haproxy", "banking-api")}
    emit("containers_before", states=initial)
    require(all(value == "true" for value in initial.values()),
            "Start a fresh three-node cluster, HAProxy, and the Compose API first")
    health = read(api, "/health")
    emit("health_before", **health)
    require("v23.1." in health["server_version"], "Expected CockroachDB v23.1")
    emit("pool_before", stats=read(api, "/health/pool"))

    accounts = []
    run_id = uuid4().hex
    for label in ("payer", "payee"):
        status, account, _ = request(api, "/accounts", body={
            "owner_name": f"integration-{run_id}-{label}", "opening_balance": str(OPENING),
        })
        require(status == 201, f"Account creation failed: HTTP {status} {account}")
        accounts.append(account["account_id"])
    payer, payee = accounts
    body = {"from_account_id": payer, "to_account_id": payee, "amount": str(AMOUNT)}
    baseline_key, transition_key, outage_key = (str(uuid4()) for _ in range(3))
    baseline, _ = transfer(api, body, baseline_key, "baseline", emit)

    emit("stop_requested", node=target)
    with ThreadPoolExecutor(max_workers=1) as executor:
        stopping = executor.submit(docker, "stop", "--time", "5", target)
        transition, _ = transfer(api, body, transition_key, "shutdown_overlap", emit)
        stopping.result()

    down = {node: state(node) for node in (*NODES, "haproxy", "banking-api")}
    emit("containers_during_outage", states=down)
    require(down[target] == "false" and all(
        value == "true" for node, value in down.items() if node != target
    ), "Expected exactly the target database node to be stopped")

    outage_receipt, replay_flag = transfer(api, body, outage_key, "confirmed_outage", emit)
    require(replay_flag == "false", "Expected a new transfer during the outage")
    replay, replay_flag = transfer(api, body, outage_key, "outage_replay", emit)
    require(replay_flag == "true" and replay == outage_receipt, "Replay changed the receipt")
    emit("health_during_outage", **read(api, "/health"))
    emit("pool_during_outage", stats=read(api, "/health/pool"))

    receipts = {key: receipt for key, receipt in (
        (baseline_key, baseline), (transition_key, transition), (outage_key, outage_receipt)
    )}
    expected_ids = {receipt["transfer_id"] for receipt in receipts.values()}
    require(len(expected_ids) == 3, "Distinct requests did not produce distinct transfers")
    expected_entries = {(payer, "DEBIT", AMOUNT), (payee, "CREDIT", AMOUNT)}
    for key, receipt in receipts.items():
        stored = read(api, f"/transfers/{receipt['transfer_id']}")
        require(stored == receipt and stored["idempotency_key"] == key
                and stored["from_account_id"] == payer and stored["to_account_id"] == payee
                and stored["status"] == "COMPLETED" and Decimal(stored["amount"]) == AMOUNT,
                f"Stored receipt mismatch for {key}")
        entries = stored["entries"]
        actual_entries = {(row["account_id"], row["entry_type"], Decimal(row["amount"]))
                          for row in entries}
        require(len(entries) == 2 and actual_entries == expected_entries,
                f"Ledger mismatch for {key}")

    balances = []
    for account_id, sign in ((payer, -1), (payee, 1)):
        path = f"/accounts/{account_id}"
        history = read(api, path + "/transfers")
        require(len(history) == 3 and {row["transfer_id"] for row in history} == expected_ids,
                f"Unexpected transfer history for {account_id}")
        balance = Decimal(read(api, path)["balance"])
        require(balance == OPENING + sign * len(receipts) * AMOUNT,
                f"Unexpected balance for {account_id}: {balance}")
        balances.append(balance)
    final_states = {node: state(node) for node in down}
    require(final_states == down, "Container states changed before the audit finished")
    emit("audit_pass", states=final_states, payer=payer, payee=payee,
         outage_transfer=outage_receipt["transfer_id"], balances=[str(value) for value in balances],
         total=str(sum(balances)), unique_transfers=len(receipts), ledger_lines=6)


def main():
    parser = argparse.ArgumentParser(description="Verify transfers on a disposable local Compose cluster.")
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--node", choices=NODES, default="roach3")
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--stop-node", action="store_true", required=True,
                        help="Stop one node in the local, disposable in-memory cluster")
    args = parser.parse_args()
    url = urlsplit(args.api)
    if url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1", "::1"):
        parser.error("--api must be a local HTTP address")
    with args.evidence.open("x", encoding="utf-8") as evidence:
        def emit(event, **details):
            row = json.dumps({"time": datetime.now(timezone.utc).isoformat(), "event": event, **details})
            print(row, flush=True)
            evidence.write(row + "\n")
            evidence.flush()

        try:
            verify(args.api.rstrip("/"), args.node, emit)
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, KeyError) as error:
            emit("verification_failed", error=str(error))
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
