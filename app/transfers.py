import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from .accounts import LEDGER_FIELDS, TRANSFER_FIELDS
from .errors import (
    AccountMissing,
    AccountNotActive,
    CurrencyClash,
    FundsShortfall,
    IdempotencyKeyBusy,
    IdempotencyKeyExpired,
    IdempotencyKeyReused,
    TransferMissing,
)
from .schemas import LedgerLine, TransferOrder, TransferReceipt

CREATED_STATUS = 201
CENT = Decimal("0.01")


@dataclass(frozen=True)
class TransferVerdict:
    http_status: int
    receipt_body: dict[str, Any]
    replayed: bool


def order_fingerprint(order: TransferOrder) -> str:
    canonical_text = json.dumps(
        {
            "from_account_id": str(order.from_account_id),
            "to_account_id": str(order.to_account_id),
            "amount": format(order.amount.quantize(CENT), "f"),
            "currency": order.currency,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical_text.encode("utf-8")).hexdigest()


def _replay_if_known(
    live_link: Connection[Any], idempotency_key: UUID, fingerprint: str
) -> TransferVerdict | None:
    remembered = live_link.execute(
        "SELECT request_hash, status, response_code, response_body, expires_at <= now() AS expired "
        "FROM idempotency_keys WHERE idempotency_key = %s",
        (idempotency_key,),
    ).fetchone()
    if remembered is None:
        return None
    if remembered["request_hash"] != fingerprint:
        raise IdempotencyKeyReused(
            f"Idempotency key {idempotency_key} was already used for a different transfer request"
        )
    if remembered["expired"]:
        # An old key is refused, never executed again: running it could move the money twice.
        raise IdempotencyKeyExpired(
            f"Idempotency key {idempotency_key} has expired; check the transfer history before retrying"
        )
    if remembered["status"] != "COMPLETED" or remembered["response_body"] is None:
        raise IdempotencyKeyBusy(
            f"Idempotency key {idempotency_key} is in state {remembered['status']}",
            {"Retry-After": "1"},
        )
    return TransferVerdict(remembered["response_code"], remembered["response_body"], True)


def _lock_parties(live_link: Connection[Any], order: TransferOrder) -> tuple[dict[str, Any], dict[str, Any]]:
    locked_rows = live_link.execute(
        "SELECT account_id, currency, balance, status FROM accounts "
        "WHERE account_id IN (%s, %s) ORDER BY account_id FOR UPDATE",
        (order.from_account_id, order.to_account_id),
    ).fetchall()
    rows_by_id = {locked_row["account_id"]: locked_row for locked_row in locked_rows}
    payer = rows_by_id.get(order.from_account_id)
    payee = rows_by_id.get(order.to_account_id)
    if payer is None:
        raise AccountMissing(f"Source account {order.from_account_id} does not exist")
    if payee is None:
        raise AccountMissing(f"Destination account {order.to_account_id} does not exist")
    return payer, payee


def _vet_parties(payer: dict[str, Any], payee: dict[str, Any], order: TransferOrder) -> None:
    for party_label, party in (("Source", payer), ("Destination", payee)):
        if party["status"] != "ACTIVE":
            raise AccountNotActive(
                f"{party_label} account {party['account_id']} is {party['status']}"
            )
        if party["currency"] != order.currency:
            raise CurrencyClash(
                f"{party_label} account {party['account_id']} holds {party['currency']}, "
                f"transfer is in {order.currency}"
            )
    if payer["balance"] < order.amount:
        raise FundsShortfall(
            f"Source account {payer['account_id']} has {payer['balance']} {payer['currency']}, "
            f"needs {order.amount}"
        )


def _shift_balance(live_link: Connection[Any], account_id: UUID, signed_delta: Decimal) -> Decimal:
    shifted = live_link.execute(
        "UPDATE accounts SET balance = balance + %s, updated_at = now() "
        "WHERE account_id = %s RETURNING balance",
        (signed_delta, account_id),
    ).fetchone()
    assert shifted is not None
    balance_now: Decimal = shifted["balance"]
    return balance_now


def execute_transfer(
    live_link: Connection[Any], idempotency_key: UUID, order: TransferOrder
) -> TransferVerdict:
    fingerprint = order_fingerprint(order)
    earlier_verdict = _replay_if_known(live_link, idempotency_key, fingerprint)
    if earlier_verdict is not None:
        return earlier_verdict

    payer, payee = _lock_parties(live_link, order)
    _vet_parties(payer, payee, order)

    live_link.execute(
        "INSERT INTO idempotency_keys (idempotency_key, request_hash, status) "
        "VALUES (%s, %s, 'IN_PROGRESS')",
        (idempotency_key, fingerprint),
    )
    transfer_row = live_link.execute(
        f"INSERT INTO transfers "
        f"(idempotency_key, from_account_id, to_account_id, amount, currency, status) "
        f"VALUES (%s, %s, %s, %s, %s, 'COMPLETED') RETURNING {TRANSFER_FIELDS}",
        (idempotency_key, order.from_account_id, order.to_account_id, order.amount, order.currency),
    ).fetchone()
    assert transfer_row is not None

    payer_balance_after = _shift_balance(live_link, order.from_account_id, -order.amount)
    payee_balance_after = _shift_balance(live_link, order.to_account_id, order.amount)

    entry_rows = live_link.execute(
        f"INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount, balance_after) "
        f"VALUES (%s, %s, 'DEBIT', %s, %s), (%s, %s, 'CREDIT', %s, %s) "
        f"RETURNING {LEDGER_FIELDS}",
        (
            transfer_row["transfer_id"], order.from_account_id, order.amount, payer_balance_after,
            transfer_row["transfer_id"], order.to_account_id, order.amount, payee_balance_after,
        ),
    ).fetchall()
    ordered_entries = sorted(
        (LedgerLine.model_validate(entry_row) for entry_row in entry_rows),
        key=lambda line: line.entry_type != "DEBIT",
    )

    receipt = TransferReceipt(**transfer_row, entries=ordered_entries)
    receipt_body = receipt.model_dump(mode="json")
    live_link.execute(
        "UPDATE idempotency_keys SET status = 'COMPLETED', response_code = %s, "
        "response_body = %s, transfer_id = %s WHERE idempotency_key = %s",
        (CREATED_STATUS, Jsonb(receipt_body), transfer_row["transfer_id"], idempotency_key),
    )
    return TransferVerdict(CREATED_STATUS, receipt_body, False)


def read_transfer(live_link: Connection[Any], transfer_id: UUID) -> TransferReceipt:
    transfer_row = live_link.execute(
        f"SELECT {TRANSFER_FIELDS} FROM transfers WHERE transfer_id = %s",
        (transfer_id,),
    ).fetchone()
    if transfer_row is None:
        raise TransferMissing(f"Transfer {transfer_id} does not exist")
    entry_rows = live_link.execute(
        f"SELECT {LEDGER_FIELDS} FROM ledger_entries WHERE transfer_id = %s "
        f"ORDER BY entry_type DESC",
        (transfer_id,),
    ).fetchall()
    entries = [LedgerLine.model_validate(entry_row) for entry_row in entry_rows]
    return TransferReceipt(**transfer_row, entries=entries)
