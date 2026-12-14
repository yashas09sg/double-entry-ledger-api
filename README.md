# Double-Entry Wallet & Ledger API

![CI Tests](https://github.com/yashas09sg/double-entry-ledger-api/actions/workflows/test.yml/badge.svg)

A production-oriented financial ledger backend built with **FastAPI**, **SQLAlchemy**, and **MySQL (InnoDB)** that enforces double-entry accounting invariants, concurrency safety, and idempotent payment processing.

## Core Engineering Guarantees

* **Double-Entry Zero-Sum Invariant:** Every transfer writes one `transactions` record and two balanced `ledger_entries` rows (`-amount` debit on sender, `+amount` credit on receiver) so every transaction's net sum equals `0`. All monetary values are stored as `BIGINT` integers in the smallest currency unit (paise/cents) to avoid floating-point rounding drift.
* **Deadlock-Free Row Locking:** `POST /transfers` acquires pessimistic row locks (`SELECT ... FOR UPDATE`) on both accounts in ascending `id` order (`min(from_id, to_id)` first), preventing race-condition overdrafts and circular deadlocks under simultaneous transfers.
* **Idempotent Retries:** Clients supply an `Idempotency-Key` header. Exact payload retries return the stored receipt without moving funds twice, while reusing a key with altered parameters is rejected with `422 Unprocessable Entity` via SHA-256 payload fingerprinting.
* **Automated Concurrency & Reconciliation Tests:** Multi-threaded `pytest` tests simulate simultaneous transfer bursts against MySQL InnoDB and verify total account balances against the append-only ledger log.

## Database Schema

| Table | Purpose |
| :--- | :--- |
| `accounts` | Wallet metadata, currency code, and non-negative integer balance (`CHECK (balance >= 0)`) |
| `transactions` | High-level financial event log (`INITIAL_DEPOSIT`, `TRANSFER`) and execution status |
| `ledger_entries` | Append-only debit (`-`) and credit (`+`) entries linked to `transactions` and `accounts` |
| `idempotency_keys` | Unique client keys, SHA-256 request hashes, and serialized JSON responses |

## API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/accounts` | Create a wallet and record an initial deposit ledger entry |
| `GET` | `/accounts/{account_id}` | Retrieve current account details and balance |
| `GET` | `/accounts/{account_id}/ledger` | Retrieve chronological debit/credit history for an account |
| `POST` | `/transfers` | Execute an atomic, idempotent transfer (`Idempotency-Key` header required) |

## Local Setup & Running Tests

1. **Clone and activate a virtual environment:**
   ```bash
   git clone [https://github.com/](https://github.com/)<your-github-username>/double-entry-ledger-api.git
   cd double-entry-ledger-api
   python -m venv venv
   # Windows PowerShell:
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt