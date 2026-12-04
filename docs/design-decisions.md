# Person 1: Database Design, Distribution & Architecture Decisions

**Course:** Distributed Database Systems — Fall 2026  
**Role:** Person 1 (Requirements, ERD, Schema, Data Distribution & Design Rationale)  
**Database:** CockroachDB v23.1  
**Application:** Simple Banking Transfer System  

---

## 1. Requirements Analysis

### Functional Requirements
- **Accounts Management:** Store customer/system accounts with a unique ID, owner name, 3-letter currency code, non-negative balance, and lifecycle status (`ACTIVE`, `FROZEN`, `CLOSED`).
- **Atomic Money Transfers:** Transfer funds between two distinct accounts (`from_account_id <> to_account_id`) with a positive transfer amount (`amount > 0.00`).
- **Double-Entry Audit Trail:** Record every balance change as immutable `DEBIT` and `CREDIT` entries in `ledger_entries` linked to a `transfers` record and `balance_after` snapshot.
- **Idempotent Requests:** Support client-supplied `idempotency_key` UUIDs so network retries or duplicate submissions do not double-debit or double-credit accounts.

### Distributed & Non-Functional Requirements
- **Serializable Isolation:** Execute balance checks, balance updates, transfer creation, and ledger writes atomically under CockroachDB's `SERIALIZABLE` isolation level to prevent lost updates, overdrafts, and double-spends under concurrent load.
- **Retry & Failover Readiness:** Schema and keys must work cleanly with application-level transaction retries (`SQLSTATE 40001` serialization conflicts) and multi-node connection failover.
- **Multi-Node Scaling & High Availability:** Run across 2–4 CockroachDB v23.1 nodes (3 nodes recommended) while avoiding single-range write hotspots during parallel insertion and node-failure stress tests.

---

## 2. Entity-Relationship Summary

See `docs/erd.md` for the full diagram. The schema uses four tables:

- **`accounts`**: Stores current account state and balance (`account_id` PK).
- **`idempotency_keys`**: Tracks incoming request keys, payload hash (`request_hash`), execution state (`IN_PROGRESS`, `COMPLETED`, `FAILED`), HTTP/status metadata, and cached response (`response_body`).
- **`transfers`**: Represents each logical transfer (`transfer_id` PK, `idempotency_key` UNIQUE FK) between `from_account_id` and `to_account_id`.
- **`ledger_entries`**: Append-only log (`entry_id` PK) of `DEBIT` and `CREDIT` postings per transfer and account.

---

## 3. Keys, Constraints & Indexes

### Primary Keys
- **Random `UUID`s (`DEFAULT gen_random_uuid()`):** Used on `accounts`, `transfers`, and `ledger_entries` so newly inserted rows are uniformly distributed across the keyspace instead of piling onto the end of a single range.
- **Client-Provided `UUID`:** Used as the primary key on `idempotency_keys` to enforce uniqueness directly at lookup/insert time.

### Foreign Keys & Integrity Constraints
- **`transfers` → `accounts`:** Enforces valid sender (`from_account_id`) and receiver (`to_account_id`) accounts; `CHECK (from_account_id <> to_account_id)` blocks self-transfers.
- **`transfers` → `idempotency_keys`:** Links each transfer to its idempotency record and enforces `UNIQUE` on `transfers.idempotency_key`.
- **`ledger_entries` → `transfers` & `accounts`:** Ties every ledger line item to a valid transfer and account.
- **Domain `CHECK` Constraints:**
  - `accounts.balance >= 0.00` prevents negative account balances at the storage/SQL boundary.
  - `transfers.amount > 0.00` and `ledger_entries.amount > 0.00` reject zero or negative transfer amounts.
  - Status and `entry_type` allow-lists prevent invalid state strings.

### Secondary Indexes
- `idx_accounts_status_currency` on `(status, currency)` for filtered account lookups.
- `idx_transfers_from_account_created` and `idx_transfers_to_account_created` on `(account_id, created_at DESC)` for outgoing/incoming transfer history.
- `idx_ledger_account_created` on `(account_id, created_at DESC)` and `idx_ledger_transfer_id` on `(transfer_id)` for statement and audit queries.
- `idx_idempotency_expires_at` on `(expires_at)` to support periodic expiration cleanup.

---

## 4. Data Distribution Strategy in CockroachDB v23.1

1. **Avoiding Tail-Range Hotspots via UUIDs:** Monotonic keys (such as `SERIAL` or `now()`) force concurrent `INSERT`s to hit the same range leaseholder, creating write bottlenecks during parallel insert tests. Random `UUID` primary keys distribute inserts across multiple ranges and nodes.
2. **3-Node Cluster for Raft Quorum:** Within the 2–4 node requirement, a **3-node** cluster provides a Raft majority quorum of 2. If 1 node is stopped during the live node-failure test, the remaining 2 nodes retain quorum and continue serving reads and writes. (A 2-node cluster loses write quorum if 1 node goes down.)
3. **Minimizing Hot-Row Contention:** Under `SERIALIZABLE` isolation, concurrent transfers debiting or crediting the *same* `accounts` row contend on that row's lock/timestamp and trigger retryable `40001` errors. Load tests should spread traffic across multiple accounts and verify that the application retries `40001` cleanly.
4. **Controlled Index Overhead:** Every secondary index adds extra key-value writes and Raft replication traffic. Keeping indexes focused on real query filters and sort orders (`created_at DESC`) protects write throughput during bulk/concurrent insertion tests.

---

## 5. Key Design Trade-offs

| Decision | Chosen Approach | Alternative | Trade-off |
| :--- | :--- | :--- | :--- |
| **Primary Keys** | Random `UUID` (`gen_random_uuid()`) | Monotonic `SERIAL` / sequence | Better write distribution across nodes; less sequential range-scan locality and larger index keys than 8-byte integers. |
| **Balance Representation** | Cached `accounts.balance` + `ledger_entries` | Purely summing `ledger_entries` | Fast `O(1)` balance checks and `CHECK (balance >= 0)` enforcement; requires updating `accounts` inside the transfer transaction (higher contention on hot accounts). |
| **Idempotency Storage** | Dedicated `idempotency_keys` table | Relying only on a `UNIQUE` key on `transfers` | Allows storing request hashes, `IN_PROGRESS`/`FAILED` states, and cached responses cleanly; adds an extra table and write per new transfer. |
| **Cluster Size** | 3 CockroachDB nodes | 2 nodes or 4 nodes | 3 nodes survives 1 node failure with Raft quorum while using less CPU/RAM than 4 nodes during local testing. |