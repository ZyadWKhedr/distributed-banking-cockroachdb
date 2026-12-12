# 3: Backend & Transaction Management

**Stack:** Python 3.12, FastAPI, Psycopg 3 (`psycopg.crdb.CrdbConnection`), `psycopg_pool` | **Database:** CockroachDB v23.1 behind HAProxy

## 1. Layout

| Path | Responsibility |
| :--- | :--- |
| `app/main.py` | FastAPI app, routes, error mapping, startup/shutdown of the pool |
| `app/retry.py` | `TransactionGateway`: runs every unit of work in one SERIALIZABLE transaction and retries it on retryable errors |
| `app/transfers.py` | The money transfer transaction, idempotent replay, transfer lookup |
| `app/accounts.py` | Account operations, history, ledger, audit totals |
| `app/schemas.py` | Request/response models and input validation |
| `app/errors.py` | Domain errors and their HTTP status codes |
| `app/database.py` | Psycopg 3 connection pool using the CockroachDB connection class |
| `app/settings.py` | Configuration from environment variables |
| `tests/` | Unit tests, database integration tests, HTTP API tests |

## 2. API

| Method | Path | Purpose | Success |
| :--- | :--- | :--- | :--- |
| GET | `/health` | Database round trip; returns the CockroachDB node that served it | 200 |
| POST | `/accounts` | Open an account with an opening balance | 201 |
| GET | `/accounts?limit=&after=&status=` | Keyset-paginated account list | 200 |
| GET | `/accounts/{id}` | Read one account | 200 |
| PATCH | `/accounts/{id}` | Change status (`ACTIVE`, `FROZEN`, `CLOSED`) | 200 |
| GET | `/accounts/{id}/transfers` | Incoming and outgoing transfers, newest first | 200 |
| GET | `/accounts/{id}/ledger` | Ledger entries for the account, newest first | 200 |
| POST | `/transfers` | Move money. Requires header `Idempotency-Key: <uuid>` | 201 |
| GET | `/transfers/{id}` | Transfer with its DEBIT and CREDIT entries | 200 |
| GET | `/audit/totals` | Account count, total money, total debits and credits | 200 |

Interactive docs: `http://localhost:8000/docs`.

Every response carries `X-Transaction-Attempts` (1 means no retry was needed). `POST /transfers` also returns `Idempotent-Replayed: true|false`.

Errors use one shape: `{"error": "<code>", "detail": "<message>"}`.

| HTTP | `error` | Cause |
| :--- | :--- | :--- |
| 404 | `account_not_found`, `transfer_not_found` | Unknown id |
| 409 | `idempotency_key_reused` | Same key sent with a different request body |
| 422 | `insufficient_funds`, `account_not_active`, `currency_mismatch` | Business rule rejected the transfer (nothing is written) |
| 422 | FastAPI validation | Bad body, bad UUID, missing `Idempotency-Key`, self-transfer |
| 503 | `transaction_retry_exhausted`, `database_unavailable` | Retry budget used up or no connection; includes `Retry-After: 1` |

## 3. The transfer transaction

All steps run inside one `BEGIN ... COMMIT` at CockroachDB's default SERIALIZABLE isolation:

```mermaid
sequenceDiagram
    participant API as FastAPI
    participant DB as CockroachDB (via HAProxy)
    API->>DB: BEGIN
    API->>DB: SELECT idempotency_keys WHERE key = ?
    alt key already completed
        DB-->>API: stored response
        API->>DB: COMMIT
        Note over API: return stored receipt, Idempotent-Replayed: true
    else new key
        API->>DB: SELECT both accounts ORDER BY account_id FOR UPDATE
        Note over API: check ACTIVE, currency, balance
        API->>DB: INSERT idempotency_keys (IN_PROGRESS)
        API->>DB: INSERT transfers
        API->>DB: UPDATE payer balance - amount
        API->>DB: UPDATE payee balance + amount
        API->>DB: INSERT 2 ledger_entries (DEBIT, CREDIT)
        API->>DB: UPDATE idempotency_keys -> COMPLETED + response
        API->>DB: COMMIT
    end
```

Design choices:
- **Atomicity.** The balance changes, the transfer row, both ledger entries and the idempotency record commit together or not at all. Outside readers never see `IN_PROGRESS`.
- **Locking order.** Both account rows are locked in one statement, sorted by `account_id`. Two opposite transfers (A to B and B to A) take the locks in the same order, which avoids deadlocks and reduces aborts.
- **Rollback.** Any exception inside the transaction (a business rule, a constraint violation, a lost connection) exits the `with connection.transaction()` block and Psycopg issues `ROLLBACK`. Rejected transfers leave no transfer, ledger or idempotency rows, so the same key can be reused after the problem is fixed.
- **Defence in depth.** The application checks the balance before writing; the schema's `CHECK (balance >= 0)` is a second guard that also rolls the transaction back.

## 4. Retry strategy (`app/retry.py`)

Each attempt takes a fresh connection from the pool and runs the whole unit of work again, as the CockroachDB transaction-retry guide recommends. Between attempts the gateway sleeps with exponential backoff and full jitter: `random(0, min(cap, base * 2^(attempt-1)))`.

| Failure | Retried? | Why |
| :--- | :--- | :--- |
| `40001` serialization failure | Always | Transaction was aborted, nothing committed |
| `40P01` deadlock | Always | Transaction was aborted |
| Connection lost before `COMMIT` was sent | Always | Server rolls back an unfinished transaction |
| Connection lost during `COMMIT`, or `40003` ambiguous result | Only if the operation is safe to replay | The commit may or may not have happened |
| `23505` unique violation on a transfer | Yes (declared transient for transfers) | Two requests raced with the same idempotency key; the retry replays the winner's receipt |
| Business rules, `23514` check, `23503` foreign key | Never | Retrying cannot change the outcome |

"Safe to replay" is true for reads, status updates and transfers (transfers are protected by the idempotency key). It is false for opening an account, so an ambiguous commit there returns 503 instead of risking a duplicate account.

After `TX_MAX_ATTEMPTS` attempts the API returns 503 `transaction_retry_exhausted`.

## 5. Configuration

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `DATABASE_URL` | `postgresql://root@localhost:26257/banking_db?sslmode=disable` | HAProxy entry point |
| `POOL_MIN_SIZE` / `POOL_MAX_SIZE` | 2 / 20 | Connection pool bounds |
| `POOL_TIMEOUT_SECONDS` | 10 | Max wait for a free connection |
| `TX_MAX_ATTEMPTS` | 8 | Attempts per transaction |
| `TX_BACKOFF_BASE_SECONDS` / `TX_BACKOFF_CAP_SECONDS` | 0.02 / 1.0 | Backoff base and ceiling |
| `APPLICATION_LABEL` | `banking-api` | `application_name` shown in the DB Console |

## 6. Running

Start the cluster first (`scripts/start-cluster`), then either:

**Locally (Windows PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
uvicorn app.main:app --port 8000
```

**Locally (Linux/macOS):**
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --port 8000
```

**In Docker, on the cluster network (connects to `haproxy:26257`):**
```bash
docker compose -f docker-compose.yml -f docker-compose.api.yml up -d --build api
```

Quick try:
```bash
curl -s -X POST localhost:8000/accounts -H "Content-Type: application/json" -d '{"owner_name":"Alice","opening_balance":"100.00"}'
curl -s -X POST localhost:8000/transfers -H "Content-Type: application/json" -H "Idempotency-Key: 6f1c1a52-6c1e-4c7a-9d0e-0b6a1f6f3b11" -d '{"from_account_id":"<alice-id>","to_account_id":"<bob-id>","amount":"25.00"}'
```

## 7. Tests

```bash
pytest
```

| File | Needs the cluster | Covers |
| :--- | :--- | :--- |
| `tests/test_retry.py` | No | Retry decisions, rollback on every failure, backoff bounds, retry budget, pool timeout |
| `tests/test_validation.py` | No | Input validation and idempotency fingerprint |
| `tests/test_database_flow.py` | Yes | Real transactions: double entry, replay, key reuse, rollback on each rejection, rollback after partial writes, a forced lost-update race that must be retried, 16 threads hammering 4 hot accounts (money conserved, no negative balance, ledger reconciles), 8 simultaneous requests with one key (one transfer), 48 parallel inserts |
| `tests/test_api.py` | Yes | Every endpoint over HTTP, status codes, headers and error bodies |

Database tests are skipped automatically when the cluster is not reachable.

## 8. Notes for the rest of the team

- **Person 4:** the pool is built in `app/database.py`; health checks, reconnect settings and failover tuning go there. The gateway already gets a new connection on every attempt, so a node failure mid-transaction is retried through HAProxy. Idempotency is enforced inside the transfer transaction because the schema requires an `idempotency_keys` row before a `transfers` row (foreign key).
- **Person 5:** use `X-Transaction-Attempts` to count retries per request and `/audit/totals` to check that total money never changes under load.
- **Person 6:** `/health` returns `gateway_node`, which shows which CockroachDB node served the request before and after a node is stopped.
