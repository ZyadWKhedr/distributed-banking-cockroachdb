New-Item -ItemType Directory -Force -Path schema, docs | Out-Null

$sql = @'
-- CockroachDB v23.1 Schema: Simple Banking Transfer System
CREATE DATABASE IF NOT EXISTS banking_db;
SET DATABASE = banking_db;

CREATE TABLE IF NOT EXISTS accounts (
    account_id      UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_name      STRING(120)     NOT NULL,
    currency        STRING(3)       NOT NULL DEFAULT 'USD',
    balance         DECIMAL(18, 2)  NOT NULL DEFAULT 0.00,
    status          STRING(16)      NOT NULL DEFAULT 'ACTIVE',
    created_at      TIMESTAMPTZ     NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ     NOT NULL DEFAULT now(),

    CONSTRAINT chk_accounts_balance_non_negative CHECK (balance >= 0.00),
    CONSTRAINT chk_accounts_status_valid CHECK (status IN ('ACTIVE', 'FROZEN', 'CLOSED')),
    CONSTRAINT chk_accounts_currency_len CHECK (char_length(currency) = 3)
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key UUID            PRIMARY KEY,
    request_hash    STRING(64)      NOT NULL,
    status          STRING(16)      NOT NULL DEFAULT 'IN_PROGRESS',
    response_code   INT4            NULL,
    response_body   JSONB           NULL,
    transfer_id     UUID            NULL,
    created_at      TIMESTAMPTZ     NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ     NOT NULL DEFAULT (now() + INTERVAL '24 hours'),

    CONSTRAINT chk_idempotency_status_valid CHECK (
        status IN ('IN_PROGRESS', 'COMPLETED', 'FAILED')
    )
);

CREATE TABLE IF NOT EXISTS transfers (
    transfer_id     UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key UUID            NOT NULL UNIQUE,
    from_account_id UUID            NOT NULL,
    to_account_id   UUID            NOT NULL,
    amount          DECIMAL(18, 2)  NOT NULL,
    currency        STRING(3)       NOT NULL DEFAULT 'USD',
    status          STRING(20)      NOT NULL DEFAULT 'COMPLETED',
    created_at      TIMESTAMPTZ     NOT NULL DEFAULT now(),

    CONSTRAINT fk_transfers_from_account
        FOREIGN KEY (from_account_id) REFERENCES accounts (account_id),
    CONSTRAINT fk_transfers_to_account
        FOREIGN KEY (to_account_id) REFERENCES accounts (account_id),
    CONSTRAINT fk_transfers_idempotency_key
        FOREIGN KEY (idempotency_key) REFERENCES idempotency_keys (idempotency_key),
    CONSTRAINT chk_transfers_amount_positive CHECK (amount > 0.00),
    CONSTRAINT chk_transfers_distinct_accounts CHECK (from_account_id <> to_account_id),
    CONSTRAINT chk_transfers_status_valid CHECK (
        status IN ('PENDING', 'COMPLETED', 'FAILED', 'REVERSED')
    )
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id        UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    transfer_id     UUID            NOT NULL,
    account_id      UUID            NOT NULL,
    entry_type      STRING(8)       NOT NULL,
    amount          DECIMAL(18, 2)  NOT NULL,
    balance_after   DECIMAL(18, 2)  NOT NULL,
    created_at      TIMESTAMPTZ     NOT NULL DEFAULT now(),

    CONSTRAINT fk_ledger_transfer
        FOREIGN KEY (transfer_id) REFERENCES transfers (transfer_id),
    CONSTRAINT fk_ledger_account
        FOREIGN KEY (account_id) REFERENCES accounts (account_id),
    CONSTRAINT chk_ledger_entry_type CHECK (entry_type IN ('DEBIT', 'CREDIT')),
    CONSTRAINT chk_ledger_amount_positive CHECK (amount > 0.00),
    CONSTRAINT chk_ledger_balance_after_non_negative CHECK (balance_after >= 0.00)
);

CREATE INDEX IF NOT EXISTS idx_accounts_status_currency
    ON accounts (status, currency);

CREATE INDEX IF NOT EXISTS idx_transfers_from_account_created
    ON transfers (from_account_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_transfers_to_account_created
    ON transfers (to_account_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ledger_account_created
    ON ledger_entries (account_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ledger_transfer_id
    ON ledger_entries (transfer_id);

CREATE INDEX IF NOT EXISTS idx_idempotency_expires_at
    ON idempotency_keys (expires_at);
'@
Set-Content -Path schema\01_init.sql -Value $sql -Encoding UTF8

$erd = @'
# Entity-Relationship Diagram (ERD)

```mermaid
erDiagram
    ACCOUNTS ||--o{ LEDGER_ENTRIES : "has entries"
    ACCOUNTS ||--o{ TRANSFERS : "sends from"
    ACCOUNTS ||--o{ TRANSFERS : "receives to"
    TRANSFERS ||--o{ LEDGER_ENTRIES : "records"
    IDEMPOTENCY_KEYS ||--o| TRANSFERS : "deduplicates"

    ACCOUNTS {
        UUID account_id PK
        STRING owner_name
        STRING currency
        DECIMAL balance
        STRING status
        TIMESTAMPTZ created_at
        TIMESTAMPTZ updated_at
    }

    IDEMPOTENCY_KEYS {
        UUID idempotency_key PK
        STRING request_hash
        STRING status
        INT4 response_code
        JSONB response_body
        UUID transfer_id
        TIMESTAMPTZ created_at
        TIMESTAMPTZ expires_at
    }

    TRANSFERS {
        UUID transfer_id PK
        UUID idempotency_key UK
        UUID from_account_id FK
        UUID to_account_id FK
        DECIMAL amount
        STRING currency
        STRING status
        TIMESTAMPTZ created_at
    }

    LEDGER_ENTRIES {
        UUID entry_id PK
        UUID transfer_id FK
        UUID account_id FK
        STRING entry_type
        DECIMAL amount
        DECIMAL balance_after
        TIMESTAMPTZ created_at
    }
```
'@
Set-Content -Path docs\erd.md -Value $erd -Encoding UTF8