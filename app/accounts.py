from typing import Any
from uuid import UUID

from psycopg import Connection

from .errors import AccountMissing, StateChangeRefused
from .schemas import AccountOpening, AccountView, BookTotals, LedgerLine, TransferSummary

ACCOUNT_FIELDS = "account_id, owner_name, currency, balance, status, created_at, updated_at"
TRANSFER_FIELDS = (
    "transfer_id, idempotency_key, from_account_id, to_account_id, "
    "amount, currency, status, created_at"
)
LEDGER_FIELDS = "entry_id, transfer_id, account_id, entry_type, amount, balance_after, created_at"


def open_account(live_link: Connection[Any], opening: AccountOpening) -> AccountView:
    fresh_row = live_link.execute(
        f"INSERT INTO accounts (owner_name, currency, balance) VALUES (%s, %s, %s) "
        f"RETURNING {ACCOUNT_FIELDS}",
        (opening.owner_name, opening.currency, opening.opening_balance),
    ).fetchone()
    account = AccountView.model_validate(fresh_row)
    if opening.opening_balance > 0:
        # Same transaction as the INSERT above, so the ledger explains every balance from day one.
        live_link.execute(
            "INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount, balance_after) "
            "VALUES (NULL, %s, 'OPENING', %s, %s)",
            (account.account_id, opening.opening_balance, opening.opening_balance),
        )
    return account


def read_account(live_link: Connection[Any], account_id: UUID) -> AccountView:
    found_row = live_link.execute(
        f"SELECT {ACCOUNT_FIELDS} FROM accounts WHERE account_id = %s",
        (account_id,),
    ).fetchone()
    if found_row is None:
        raise AccountMissing(f"Account {account_id} does not exist")
    return AccountView.model_validate(found_row)


def browse_accounts(
    live_link: Connection[Any],
    page_size: int,
    resume_after: UUID | None,
    state_filter: str | None,
) -> list[AccountView]:
    filters: list[str] = []
    bound_values: list[Any] = []
    if resume_after is not None:
        filters.append("account_id > %s")
        bound_values.append(resume_after)
    if state_filter is not None:
        filters.append("status = %s")
        bound_values.append(state_filter)
    where_clause = f"WHERE {' AND '.join(filters)} " if filters else ""
    bound_values.append(page_size)
    page_rows = live_link.execute(
        f"SELECT {ACCOUNT_FIELDS} FROM accounts {where_clause}ORDER BY account_id LIMIT %s",
        bound_values,
    ).fetchall()
    return [AccountView.model_validate(page_row) for page_row in page_rows]


def set_account_state(live_link: Connection[Any], account_id: UUID, new_state: str) -> AccountView:
    current = live_link.execute(
        "SELECT status, balance FROM accounts WHERE account_id = %s FOR UPDATE",
        (account_id,),
    ).fetchone()
    if current is None:
        raise AccountMissing(f"Account {account_id} does not exist")
    if current["status"] == "CLOSED" and new_state != "CLOSED":
        raise StateChangeRefused(f"Account {account_id} is CLOSED and cannot be reopened")
    if new_state == "CLOSED" and current["balance"] != 0:
        raise StateChangeRefused(
            f"Account {account_id} still holds {current['balance']}; move the money out before closing"
        )
    touched_row = live_link.execute(
        f"UPDATE accounts SET status = %s, updated_at = now() WHERE account_id = %s "
        f"RETURNING {ACCOUNT_FIELDS}",
        (new_state, account_id),
    ).fetchone()
    return AccountView.model_validate(touched_row)


def _ensure_account_exists(live_link: Connection[Any], account_id: UUID) -> None:
    presence = live_link.execute(
        "SELECT 1 FROM accounts WHERE account_id = %s",
        (account_id,),
    ).fetchone()
    if presence is None:
        raise AccountMissing(f"Account {account_id} does not exist")


def account_transfer_history(
    live_link: Connection[Any], account_id: UUID, page_size: int
) -> list[TransferSummary]:
    _ensure_account_exists(live_link, account_id)
    history_rows = live_link.execute(
        f"SELECT {TRANSFER_FIELDS} FROM ("
        f"SELECT {TRANSFER_FIELDS} FROM transfers WHERE from_account_id = %s "
        f"UNION ALL "
        f"SELECT {TRANSFER_FIELDS} FROM transfers WHERE to_account_id = %s"
        f") AS touching ORDER BY created_at DESC, transfer_id LIMIT %s",
        (account_id, account_id, page_size),
    ).fetchall()
    return [TransferSummary.model_validate(history_row) for history_row in history_rows]


def account_ledger(live_link: Connection[Any], account_id: UUID, page_size: int) -> list[LedgerLine]:
    _ensure_account_exists(live_link, account_id)
    ledger_rows = live_link.execute(
        f"SELECT {LEDGER_FIELDS} FROM ledger_entries WHERE account_id = %s "
        f"ORDER BY created_at DESC, entry_id LIMIT %s",
        (account_id, page_size),
    ).fetchall()
    return [LedgerLine.model_validate(ledger_row) for ledger_row in ledger_rows]


def book_totals(live_link: Connection[Any]) -> BookTotals:
    account_side = live_link.execute(
        "SELECT count(*) AS account_count, COALESCE(sum(balance), 0) AS total_balance FROM accounts"
    ).fetchone()
    transfer_side = live_link.execute(
        "SELECT count(*) AS transfer_count FROM transfers"
    ).fetchone()
    ledger_side = live_link.execute(
        "SELECT "
        "COALESCE(sum(amount) FILTER (WHERE entry_type = 'DEBIT'), 0) AS total_debits, "
        "COALESCE(sum(amount) FILTER (WHERE entry_type = 'CREDIT'), 0) AS total_credits, "
        "COALESCE(sum(amount) FILTER (WHERE entry_type = 'OPENING'), 0) AS total_opening "
        "FROM ledger_entries"
    ).fetchone()
    assert account_side is not None and transfer_side is not None and ledger_side is not None
    return BookTotals(**account_side, **transfer_side, **ledger_side)
