"""Person 4: keep sending transfers while a database node is stopped, then audit the result.

Terminal 1:  python tools/recovery_test.py --api http://localhost:8000 --seconds 90
Terminal 2:  docker stop roach3        (after ~20 s)   ...   docker start roach3   (after ~60 s)

Every request uses an Idempotency-Key and is re-sent on 503 / connection errors, exactly
like a careful client. At the end the script checks the invariants that must survive a node
failure: money is conserved, no negative balance, no duplicate transfers, ledger balanced.
"""
import argparse
import os
import random
import sys
import threading
import time
import uuid
from collections import Counter
from decimal import Decimal

import httpx

AUTH_HEADERS = {"X-API-Key": os.environ["BANK_API_KEY"]} if os.environ.get("BANK_API_KEY") else {}

RETRYABLE = {502, 503, 504}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--seconds", type=int, default=90)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--accounts", type=int, default=20)
    args = ap.parse_args()

    setup = httpx.Client(base_url=args.api, headers=AUTH_HEADERS, timeout=20)
    ids = [
        setup.post("/accounts", json={"owner_name": f"recovery-{i}", "opening_balance": "1000.00"}).json()["account_id"]
        for i in range(args.accounts)
    ]
    before = setup.get("/audit/totals").json()
    print(f"setup done: {len(ids)} accounts, total balance before = {before['total_balance']}")

    stop_at = time.time() + args.seconds
    lock = threading.Lock()
    outcomes: Counter[str] = Counter()
    sent_keys: set[str] = set()
    timeline: Counter[int] = Counter()  # second -> successes
    t0 = time.time()

    def worker() -> None:
        client = httpx.Client(base_url=args.api, headers=AUTH_HEADERS, timeout=15)
        while time.time() < stop_at:
            src, dst = random.sample(ids, 2)
            key = str(uuid.uuid4())
            body = {"from_account_id": src, "to_account_id": dst, "amount": f"{random.randint(1, 20)}.00"}
            with lock:
                sent_keys.add(key)
            result = "gave_up"
            for attempt in range(8):  # client-side retries reuse the SAME key
                try:
                    r = client.post("/transfers", json=body, headers={"Idempotency-Key": key})
                except httpx.TransportError:
                    result = "retried_after_connection_error"
                    time.sleep(0.3)
                    continue
                if r.status_code in RETRYABLE:
                    result = f"retried_after_{r.status_code}"
                    time.sleep(min(float(r.headers.get("Retry-After", "1")), 1.0))
                    continue
                result = "ok" if r.status_code == 201 else f"rejected_{r.status_code}"
                break
            with lock:
                outcomes[result] += 1
                if result == "ok":
                    timeline[int(time.time() - t0)] += 1

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(args.workers)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        time.sleep(5)
        try:
            h = setup.get("/health").json()
            print(f"[{int(time.time() - t0):>3}s] gateway_node={h['gateway_node']} ok_so_far={outcomes['ok']}")
        except Exception as error:  # the API itself may be briefly unreachable
            print(f"[{int(time.time() - t0):>3}s] health check failed: {type(error).__name__}")
    for t in threads:
        t.join()

    after = setup.get("/audit/totals").json()
    if "total_balance" not in after or "total_balance" not in before:
        print("\nRESULT: FAIL (cluster unavailable at audit time; the database lost quorum or the API is down)")
        print("Hint: with in-memory stores, stop only ONE node and do not restart it during the test.")
        return 1
    print("\n=== outcome of every logical transfer (one per idempotency key) ===")
    for name, count in outcomes.most_common():
        print(f"  {name:36s} {count}")
    stalled = [s for s in range(int(args.seconds)) if timeline[s] == 0]
    print(f"seconds with zero successful transfers: {len(stalled)} of {args.seconds}")
    longest = run = 0
    for second in range(int(args.seconds)):
        run = run + 1 if timeline[second] == 0 else 0
        longest = max(longest, run)
    print(f"longest pause: {longest} s")

    conserved = Decimal(before["total_balance"]) == Decimal(after["total_balance"])
    balanced = Decimal(after["total_debits"]) == Decimal(after["total_credits"])
    min_balance = min(Decimal(setup.get(f"/accounts/{i}").json()["balance"]) for i in ids)
    transfers_made = after["transfer_count"] - before["transfer_count"]
    print("\n=== consistency audit ===")
    print(f"total balance conserved : {conserved} ({before['total_balance']} -> {after['total_balance']})")
    print(f"debits == credits       : {balanced}")
    print(f"min account balance >= 0: {min_balance >= 0} ({min_balance})")
    # A request that "gave up" may still have committed (ambiguous commit), so allow that slack.
    in_range = outcomes["ok"] <= transfers_made <= outcomes["ok"] + outcomes["gave_up"]
    print(f"transfers committed ({transfers_made}) within [{outcomes['ok']}, {outcomes['ok'] + outcomes['gave_up']}]: {in_range}")
    ok = conserved and balanced and min_balance >= 0 and in_range
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
