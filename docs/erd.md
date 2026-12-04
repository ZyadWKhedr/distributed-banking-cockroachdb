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
