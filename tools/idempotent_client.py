"""Person 4: reliable client demo - safe to retry because every request carries an Idempotency-Key.

Sends ONE transfer with ONE key, deliberately re-sending it several times (as a client
would after a timeout or a 503). The server must create exactly one transfer; all the
other sends must come back as replays (Idempotent-Replayed: true).

    python tools/idempotent_client.py --api http://localhost:8000 --sends 5
"""
import argparse
import os
import sys
import time
import uuid

import httpx

AUTH_HEADERS = {"X-API-Key": os.environ["BANK_API_KEY"]} if os.environ.get("BANK_API_KEY") else {}

RETRYABLE_STATUS = {502, 503, 504}


def send_with_retries(client: httpx.Client, url: str, key: str, body: dict, tries: int = 6) -> httpx.Response:
    last_error: Exception | None = None
    for attempt in range(1, tries + 1):
        try:
            response = client.post(url, json=body, headers={"Idempotency-Key": key})
            if response.status_code not in RETRYABLE_STATUS:
                return response
            wait = float(response.headers.get("Retry-After", "1"))
        except httpx.TransportError as error:  # connection refused / reset / timeout
            last_error = error
            wait = min(0.25 * 2 ** (attempt - 1), 4.0)
        time.sleep(wait)
    raise RuntimeError(f"gave up after {tries} tries: {last_error}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--sends", type=int, default=5)
    args = parser.parse_args()

    with httpx.Client(base_url=args.api, headers=AUTH_HEADERS, timeout=15) as client:
        a = client.post("/accounts", json={"owner_name": "idem-A", "opening_balance": "100.00"}).json()
        b = client.post("/accounts", json={"owner_name": "idem-B", "opening_balance": "0.00"}).json()
        body = {"from_account_id": a["account_id"], "to_account_id": b["account_id"], "amount": "10.00"}
        key = str(uuid.uuid4())

        transfer_ids, replays = set(), 0
        for n in range(1, args.sends + 1):
            r = send_with_retries(client, "/transfers", key, body)
            replayed = r.headers.get("Idempotent-Replayed") == "true"
            replays += replayed
            transfer_ids.add(r.json().get("transfer_id"))
            print(f"send {n}: HTTP {r.status_code} replayed={replayed} attempts={r.headers.get('X-Transaction-Attempts')}")

        balance_a = client.get(f"/accounts/{a['account_id']}").json()["balance"]
        balance_b = client.get(f"/accounts/{b['account_id']}").json()["balance"]
        print(f"distinct transfers created: {len(transfer_ids)} | replays: {replays}")
        print(f"balance A={balance_a} (expected 90.00)  balance B={balance_b} (expected 10.00)")
        ok = len(transfer_ids) == 1 and replays == args.sends - 1 and balance_a == "90.00" and balance_b == "10.00"
        print("RESULT:", "PASS - no duplicate money movement" if ok else "FAIL")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
