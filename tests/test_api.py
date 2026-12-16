from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.settings import load_knobs


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(app) as live_client:
        pulse = live_client.get("/health")
        if pulse.status_code != 200:
            pytest.skip(f"API tests need a running CockroachDB cluster (health returned {pulse.status_code})")
        yield live_client


def money(raw_value: Any) -> Decimal:
    return Decimal(str(raw_value))


def open_account(client: TestClient, opening_balance: str, currency: str = "USD") -> dict[str, Any]:
    reply = client.post(
        "/accounts",
        json={"owner_name": f"api-{uuid4().hex[:8]}", "currency": currency, "opening_balance": opening_balance},
    )
    assert reply.status_code == 201, reply.text
    assert int(reply.headers["X-Transaction-Attempts"]) >= 1
    body: dict[str, Any] = reply.json()
    return body


def transfer(
    client: TestClient, payer: str, payee: str, amount: str, idempotency_key: str | None = None
) -> Any:
    return client.post(
        "/transfers",
        json={"from_account_id": payer, "to_account_id": payee, "amount": amount, "currency": "USD"},
        headers={"Idempotency-Key": idempotency_key or str(uuid4())},
    )


def balance(client: TestClient, account_id: str) -> Decimal:
    return money(client.get(f"/accounts/{account_id}").json()["balance"])


def test_health_reports_gateway_node(client: TestClient) -> None:
    pulse = client.get("/health").json()
    assert pulse["status"] == "ok"
    assert pulse["gateway_node"] >= 1
    assert "CockroachDB" in pulse["server_version"]


def test_open_then_read_account(client: TestClient) -> None:
    created = open_account(client, "12.50")
    fetched = client.get(f"/accounts/{created['account_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["account_id"] == created["account_id"]
    assert money(fetched.json()["balance"]) == Decimal("12.50")
    assert fetched.json()["status"] == "ACTIVE"


def test_unknown_account_uses_error_envelope(client: TestClient) -> None:
    reply = client.get(f"/accounts/{uuid4()}")
    assert reply.status_code == 404
    assert reply.json()["error"] == "account_not_found"


@pytest.mark.parametrize(
    "bad_body",
    [
        {"owner_name": "x", "currency": "usd"},
        {"owner_name": "", "currency": "USD"},
        {"owner_name": "x", "opening_balance": "-5"},
        {"owner_name": "x", "surprise": True},
    ],
)
def test_invalid_account_payloads_are_rejected(client: TestClient, bad_body: dict[str, Any]) -> None:
    assert client.post("/accounts", json=bad_body).status_code == 422


def test_transfer_then_replay_is_idempotent(client: TestClient) -> None:
    payer = open_account(client, "100.00")["account_id"]
    payee = open_account(client, "0.00")["account_id"]
    shared_key = str(uuid4())

    first = transfer(client, payer, payee, "30.25", shared_key)
    assert first.status_code == 201, first.text
    assert first.headers["Idempotent-Replayed"] == "false"
    assert [entry["entry_type"] for entry in first.json()["entries"]] == ["DEBIT", "CREDIT"]

    second = transfer(client, payer, payee, "30.25", shared_key)
    assert second.status_code == 201
    assert second.headers["Idempotent-Replayed"] == "true"
    assert second.json() == first.json()

    assert balance(client, payer) == Decimal("69.75")
    assert balance(client, payee) == Decimal("30.25")


def test_transfer_requires_valid_idempotency_key(client: TestClient) -> None:
    payer = open_account(client, "10.00")["account_id"]
    payee = open_account(client, "0.00")["account_id"]
    body = {"from_account_id": payer, "to_account_id": payee, "amount": "1.00"}
    assert client.post("/transfers", json=body).status_code == 422
    assert client.post("/transfers", json=body, headers={"Idempotency-Key": "not-a-uuid"}).status_code == 422


def test_reusing_key_for_other_payload_conflicts(client: TestClient) -> None:
    payer = open_account(client, "10.00")["account_id"]
    payee = open_account(client, "0.00")["account_id"]
    shared_key = str(uuid4())
    assert transfer(client, payer, payee, "1.00", shared_key).status_code == 201
    clash = transfer(client, payer, payee, "2.00", shared_key)
    assert clash.status_code == 409
    assert clash.json()["error"] == "idempotency_key_reused"
    assert balance(client, payer) == Decimal("9.00")


def test_insufficient_funds_changes_nothing(client: TestClient) -> None:
    payer = open_account(client, "5.00")["account_id"]
    payee = open_account(client, "0.00")["account_id"]
    refused = transfer(client, payer, payee, "500.00")
    assert refused.status_code == 422
    assert refused.json()["error"] == "insufficient_funds"
    assert balance(client, payer) == Decimal("5.00")
    assert balance(client, payee) == Decimal("0.00")
    assert client.get(f"/accounts/{payer}/transfers").json() == []


def test_self_transfer_is_rejected(client: TestClient) -> None:
    lone = open_account(client, "5.00")["account_id"]
    assert transfer(client, lone, lone, "1.00").status_code == 422


def test_frozen_account_cannot_receive(client: TestClient) -> None:
    payer = open_account(client, "5.00")["account_id"]
    payee = open_account(client, "0.00")["account_id"]
    frozen = client.patch(f"/accounts/{payee}", json={"status": "FROZEN"})
    assert frozen.status_code == 200
    assert frozen.json()["status"] == "FROZEN"
    refused = transfer(client, payer, payee, "1.00")
    assert refused.status_code == 422
    assert refused.json()["error"] == "account_not_active"


def test_history_ledger_and_lookup_endpoints(client: TestClient) -> None:
    payer = open_account(client, "50.00")["account_id"]
    payee = open_account(client, "0.00")["account_id"]
    receipt = transfer(client, payer, payee, "7.00").json()

    history = client.get(f"/accounts/{payer}/transfers").json()
    assert [row["transfer_id"] for row in history] == [receipt["transfer_id"]]

    ledger = client.get(f"/accounts/{payee}/ledger").json()
    assert len(ledger) == 1
    assert ledger[0]["entry_type"] == "CREDIT"
    assert money(ledger[0]["balance_after"]) == Decimal("7.00")

    looked_up = client.get(f"/transfers/{receipt['transfer_id']}")
    assert looked_up.status_code == 200
    assert looked_up.json()["transfer_id"] == receipt["transfer_id"]
    assert len(looked_up.json()["entries"]) == 2

    missing = client.get(f"/transfers/{uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["error"] == "transfer_not_found"


def test_account_listing_pages_by_id(client: TestClient) -> None:
    for _ in range(3):
        open_account(client, "1.00")
    first_page = client.get("/accounts", params={"limit": 2}).json()
    assert len(first_page) == 2
    next_page = client.get("/accounts", params={"limit": 2, "after": first_page[-1]["account_id"]}).json()
    assert all(row["account_id"] > first_page[-1]["account_id"] for row in next_page)
    assert client.get("/accounts", params={"limit": 0}).status_code == 422


def test_audit_totals_balance_the_books(client: TestClient) -> None:
    totals = client.get("/audit/totals").json()
    assert money(totals["total_debits"]) == money(totals["total_credits"])
    assert totals["account_count"] >= 1


def test_opening_balance_is_written_to_the_ledger(client: TestClient) -> None:
    account = open_account(client, "40.00")["account_id"]
    ledger = client.get(f"/accounts/{account}/ledger").json()
    assert [(row["entry_type"], row["transfer_id"]) for row in ledger] == [("OPENING", None)]
    totals = client.get("/audit/totals").json()
    assert money(totals["total_balance"]) == (
        money(totals["total_opening"]) + money(totals["total_credits"]) - money(totals["total_debits"])
    )


def test_closed_account_rules(client: TestClient) -> None:
    funded = open_account(client, "5.00")["account_id"]
    refused = client.patch(f"/accounts/{funded}", json={"status": "CLOSED"})
    assert refused.status_code == 409 and refused.json()["error"] == "state_change_refused"
    empty = open_account(client, "0.00")["account_id"]
    assert client.patch(f"/accounts/{empty}", json={"status": "CLOSED"}).status_code == 200
    assert client.patch(f"/accounts/{empty}", json={"status": "ACTIVE"}).status_code == 409


def test_expired_key_is_refused_and_moves_nothing(client: TestClient) -> None:
    payer = open_account(client, "20.00")["account_id"]
    payee = open_account(client, "0.00")["account_id"]
    key = str(uuid4())
    body = {"from_account_id": payer, "to_account_id": payee, "amount": "5.00"}
    assert client.post("/transfers", json=body, headers={"Idempotency-Key": key}).status_code == 201
    with psycopg.connect(load_knobs().database_url) as link:
        link.execute("UPDATE idempotency_keys SET expires_at = now() WHERE idempotency_key = %s", (key,))
    again = client.post("/transfers", json=body, headers={"Idempotency-Key": key})
    assert again.status_code == 409 and again.json()["error"] == "idempotency_key_expired"
    assert money(client.get(f"/accounts/{payer}").json()["balance"]) == Decimal("15.00")


def test_api_key_is_enforced_when_configured(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BANK_API_KEY", "s3cret")
    assert client.get("/accounts").status_code == 401
    assert client.get("/accounts", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/accounts", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert client.get("/health").status_code == 200
