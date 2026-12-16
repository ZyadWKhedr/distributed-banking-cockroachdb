import random
import threading
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from app import accounts, transfers
from app.database import build_pool
from app.errors import (
    AccountMissing,
    AccountNotActive,
    ApiFault,
    CurrencyClash,
    FundsShortfall,
    IdempotencyKeyReused,
)
from app.retry import UNIQUE_COLLISION, BackoffPlan, TransactionGateway
from app.schemas import AccountOpening, TransferOrder
from app.settings import load_knobs

WORKER_COUNT = 16


@pytest.fixture(scope="module")
def gateway() -> Iterator[TransactionGateway]:
    knobs = replace(load_knobs(), pool_floor=1, pool_ceiling=WORKER_COUNT + 4, pool_wait_seconds=15)
    pool = build_pool(knobs)
    pool.open()
    try:
        with pool.connection() as probe:
            probe.execute("SELECT 1")
    except psycopg.OperationalError as unreachable:
        pool.close()
        pytest.skip(f"Database at DATABASE_URL is not reachable: {unreachable}")
    yield TransactionGateway(
        pool, BackoffPlan(attempt_budget=25, seed_seconds=0.01, cap_seconds=0.25)
    )
    pool.close()


def open_funded(gateway: TransactionGateway, opening_balance: str, currency: str = "USD") -> UUID:
    opening = AccountOpening(
        owner_name=f"pytest-{uuid4().hex[:8]}",
        currency=currency,
        opening_balance=Decimal(opening_balance),
    )
    return gateway.run(lambda live_link: accounts.open_account(live_link, opening), replay_safe=False).value.account_id


def balance_of(gateway: TransactionGateway, account_id: UUID) -> Decimal:
    return gateway.run(lambda live_link: accounts.read_account(live_link, account_id), replay_safe=True).value.balance


def send(
    gateway: TransactionGateway, idempotency_key: UUID, order: TransferOrder
) -> tuple[transfers.TransferVerdict, int]:
    settled = gateway.run(
        lambda live_link: transfers.execute_transfer(live_link, idempotency_key, order),
        replay_safe=True,
        transient_codes=frozenset({UNIQUE_COLLISION}),
    )
    return settled.value, settled.attempts


def rows_for(gateway: TransactionGateway, query: str, bound: tuple[Any, ...]) -> list[dict[str, Any]]:
    return gateway.run(lambda live_link: live_link.execute(query, bound).fetchall(), replay_safe=True).value


def test_transfer_moves_money_and_writes_double_entry(gateway: TransactionGateway) -> None:
    payer, payee = open_funded(gateway, "100.00"), open_funded(gateway, "5.00")
    order = TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("30.25"))
    verdict, _attempts = send(gateway, uuid4(), order)

    assert verdict.http_status == 201
    assert verdict.replayed is False
    assert balance_of(gateway, payer) == Decimal("69.75")
    assert balance_of(gateway, payee) == Decimal("35.25")

    entries = verdict.receipt_body["entries"]
    assert [entry["entry_type"] for entry in entries] == ["DEBIT", "CREDIT"]
    assert entries[0]["balance_after"] == "69.75"
    assert entries[1]["balance_after"] == "35.25"

    stored = transfers.read_transfer
    receipt = gateway.run(
        lambda live_link: stored(live_link, UUID(verdict.receipt_body["transfer_id"])), replay_safe=True
    ).value
    assert receipt.amount == Decimal("30.25")
    assert len(receipt.entries) == 2


def test_replay_returns_same_receipt_without_moving_money_twice(gateway: TransactionGateway) -> None:
    payer, payee = open_funded(gateway, "50.00"), open_funded(gateway, "0.00")
    order = TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("20"))
    shared_key = uuid4()
    first, _ = send(gateway, shared_key, order)
    second, _ = send(gateway, shared_key, order)

    assert second.replayed is True
    assert second.http_status == first.http_status == 201
    assert second.receipt_body == first.receipt_body
    assert balance_of(gateway, payer) == Decimal("30.00")
    assert balance_of(gateway, payee) == Decimal("20.00")


def test_reused_key_with_different_payload_is_rejected(gateway: TransactionGateway) -> None:
    payer, payee = open_funded(gateway, "50.00"), open_funded(gateway, "0.00")
    shared_key = uuid4()
    send(gateway, shared_key, TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("1")))
    with pytest.raises(IdempotencyKeyReused):
        send(gateway, shared_key, TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("2")))
    assert balance_of(gateway, payer) == Decimal("49.00")


@pytest.mark.parametrize(
    "scenario",
    ["insufficient_funds", "missing_destination", "frozen_destination", "currency_mismatch"],
)
def test_rejected_transfer_rolls_back_everything(gateway: TransactionGateway, scenario: str) -> None:
    payer = open_funded(gateway, "10.00")
    payee = open_funded(gateway, "0.00", currency="EUR" if scenario == "currency_mismatch" else "USD")
    amount = Decimal("999.00") if scenario == "insufficient_funds" else Decimal("1.00")
    destination = uuid4() if scenario == "missing_destination" else payee
    if scenario == "frozen_destination":
        gateway.run(lambda live_link: accounts.set_account_state(live_link, payee, "FROZEN"), replay_safe=True)
    expected_fault: type[ApiFault] = {
        "insufficient_funds": FundsShortfall,
        "missing_destination": AccountMissing,
        "frozen_destination": AccountNotActive,
        "currency_mismatch": CurrencyClash,
    }[scenario]

    rejected_key = uuid4()
    with pytest.raises(expected_fault):
        send(gateway, rejected_key, TransferOrder(from_account_id=payer, to_account_id=destination, amount=amount))

    assert balance_of(gateway, payer) == Decimal("10.00")
    assert balance_of(gateway, payee) == Decimal("0.00")
    assert rows_for(gateway, "SELECT 1 FROM idempotency_keys WHERE idempotency_key = %s", (rejected_key,)) == []
    assert rows_for(gateway, "SELECT 1 FROM transfers WHERE from_account_id = %s", (payer,)) == []
    assert rows_for(gateway, "SELECT 1 FROM ledger_entries WHERE account_id = %s AND entry_type <> 'OPENING'", (payer,)) == []


def test_failure_after_partial_writes_rolls_back_atomically(gateway: TransactionGateway) -> None:
    payer, payee = open_funded(gateway, "40.00"), open_funded(gateway, "0.00")

    def debit_then_explode(live_link: psycopg.Connection[Any]) -> None:
        live_link.execute(
            "UPDATE accounts SET balance = balance - 15 WHERE account_id = %s", (payer,)
        )
        live_link.execute(
            "UPDATE accounts SET balance = balance + 15 WHERE account_id = %s", (payee,)
        )
        live_link.execute(
            "UPDATE accounts SET balance = balance - 1000 WHERE account_id = %s", (payer,)
        )

    with pytest.raises(psycopg.errors.CheckViolation):
        gateway.run(debit_then_explode, replay_safe=False)
    assert balance_of(gateway, payer) == Decimal("40.00")
    assert balance_of(gateway, payee) == Decimal("0.00")


def test_lost_update_race_is_detected_and_retried(gateway: TransactionGateway) -> None:
    contested = open_funded(gateway, "100.00")
    both_have_read = threading.Barrier(2, timeout=20)
    attempts_by_racer: Counter[str] = Counter()

    def read_then_bump(racer: str) -> int:
        def unit_of_work(live_link: psycopg.Connection[Any]) -> None:
            attempts_by_racer[racer] += 1
            seen = live_link.execute(
                "SELECT balance FROM accounts WHERE account_id = %s", (contested,)
            ).fetchone()
            assert seen is not None
            if attempts_by_racer[racer] == 1:
                both_have_read.wait()
            live_link.execute(
                "UPDATE accounts SET balance = %s WHERE account_id = %s",
                (seen["balance"] + Decimal("1.00"), contested),
            )

        return gateway.run(unit_of_work, replay_safe=False).attempts

    with ThreadPoolExecutor(max_workers=2) as racers:
        attempt_counts = list(racers.map(read_then_bump, ["left", "right"]))

    assert balance_of(gateway, contested) == Decimal("102.00")
    assert max(attempt_counts) >= 2


def test_concurrent_transfers_on_hot_accounts_conserve_money(gateway: TransactionGateway) -> None:
    hot_accounts = [open_funded(gateway, "1000.00") for _ in range(4)]
    tally: Counter[str] = Counter()
    tally_guard = threading.Lock()

    def hammer(worker_seed: int) -> None:
        dice = random.Random(worker_seed)
        for _ in range(25):
            payer, payee = dice.sample(hot_accounts, 2)
            order = TransferOrder(
                from_account_id=payer,
                to_account_id=payee,
                amount=Decimal(dice.randint(1, 400)),
            )
            try:
                _verdict, attempts = send(gateway, uuid4(), order)
                outcome = "completed"
            except FundsShortfall:
                attempts, outcome = 1, "insufficient_funds"
            with tally_guard:
                tally[outcome] += 1
                tally["extra_attempts"] += attempts - 1

    with ThreadPoolExecutor(max_workers=WORKER_COUNT) as crew:
        list(crew.map(hammer, range(WORKER_COUNT)))

    assert tally["completed"] + tally["insufficient_funds"] == WORKER_COUNT * 25
    final_balances = [balance_of(gateway, account_id) for account_id in hot_accounts]
    assert sum(final_balances) == Decimal("4000.00")
    assert all(balance >= 0 for balance in final_balances)

    for account_id, final_balance in zip(hot_accounts, final_balances, strict=True):
        movement = rows_for(
            gateway,
            "SELECT "
            "COALESCE(sum(amount) FILTER (WHERE entry_type = 'CREDIT'), 0) AS credited, "
            "COALESCE(sum(amount) FILTER (WHERE entry_type = 'DEBIT'), 0) AS debited "
            "FROM ledger_entries WHERE account_id = %s",
            (account_id,),
        )[0]
        assert Decimal("1000.00") + movement["credited"] - movement["debited"] == final_balance

    transfer_total = rows_for(
        gateway,
        "SELECT count(*) AS completed FROM transfers WHERE from_account_id IN (%s, %s, %s, %s)",
        tuple(hot_accounts),
    )[0]["completed"]
    assert transfer_total == tally["completed"]
    print(f"\nhot-account run: {dict(tally)}")


def test_same_key_fired_concurrently_creates_one_transfer(gateway: TransactionGateway) -> None:
    payer, payee = open_funded(gateway, "100.00"), open_funded(gateway, "0.00")
    order = TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("10"))
    shared_key = uuid4()
    starting_gun = threading.Barrier(8, timeout=20)

    def fire(_shot: int) -> transfers.TransferVerdict:
        starting_gun.wait()
        return send(gateway, shared_key, order)[0]

    with ThreadPoolExecutor(max_workers=8) as shooters:
        verdicts = list(shooters.map(fire, range(8)))

    assert len({verdict.receipt_body["transfer_id"] for verdict in verdicts}) == 1
    assert sum(not verdict.replayed for verdict in verdicts) == 1
    assert balance_of(gateway, payer) == Decimal("90.00")
    assert balance_of(gateway, payee) == Decimal("10.00")


def test_parallel_account_openings_all_land(gateway: TransactionGateway) -> None:
    starting_gun = threading.Barrier(WORKER_COUNT, timeout=20)

    def open_one(_slot: int) -> UUID:
        starting_gun.wait()
        return open_funded(gateway, "1.00")

    with ThreadPoolExecutor(max_workers=WORKER_COUNT) as crew:
        opened = list(crew.map(open_one, range(WORKER_COUNT * 3)))

    assert len(set(opened)) == WORKER_COUNT * 3
