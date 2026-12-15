# Double-Entry Wallet & Ledger API

A production-oriented financial ledger backend built with **FastAPI**, **SQLAlchemy**, **MySQL 8.0**, **Alembic**, and **Docker Compose**. Designed for strict monetary integrity, concurrent transfer safety, and idempotent payment retries.

## Core Architecture & Guarantees

- **Immutable Double-Entry Accounting:** Every deposit or transfer writes balanced `ledger_entries` (equal and opposite integer amounts stored in minor currency units such as paise/cents) linked to a parent `Transaction` record.
- **Concurrency & Deadlock Protection:** Transfers lock participating accounts in canonical ascending `account_id` order (`SELECT ... FOR UPDATE`) inside an atomic database transaction, preventing race-condition overdrafts and cross-transaction deadlocks.
- **Idempotent Transfers (`Idempotency-Key`):** Retrying a transfer with the same `Idempotency-Key` and identical payload returns the cached response without double-charging. Reusing a key with modified transfer parameters returns `422 Unprocessable Entity`.
- **JWT Authentication & Ownership Enforcement:** Passwords are salted and hashed with `bcrypt`, authenticated via OAuth2 Bearer tokens (`PyJWT`), and enforced across account reads, ledger queries, and outgoing transfers (`401` / `403`).
- **Paginated & Filterable Ledger History:** `GET /accounts/{account_id}/ledger` supports bounded `limit` (`1–100`), `offset`, and optional `reference_type` filtering (`INITIAL_DEPOSIT` or `TRANSFER`) with `total` and `has_more` metadata.
- **Versioned Migrations & Containerization:** Database schema changes are managed with **Alembic** and automatically applied on container startup via **Docker Compose**.

## Tech Stack

- **Framework:** Python 3.12, FastAPI, Pydantic v2, Uvicorn
- **Database & Migrations:** MySQL 8.0, SQLAlchemy 2.0, PyMySQL, Alembic
- **Security:** PyJWT, bcrypt, python-multipart
- **Testing & CI:** Pytest, FastAPI `TestClient`, GitHub Actions (with MySQL 8.0 service container)
- **Containerization:** Docker, Docker Compose

## Quickstart with Docker Compose

Run the entire API and MySQL 8.0 stack with a single command:

```bash
docker compose up --build -d
```

- **Swagger UI:** `http://localhost:8000/docs`
- **MySQL Host Port:** `3307` (mapped to container port `3306`)

To stop the services:

```bash
docker compose down
```

## Local Development Setup

1. **Create and activate a virtual environment:**
   ```bash
   python -m venv venv
   # Windows PowerShell:
   .\venv\Scripts\Activate.ps1
   ```
2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
3. **Configure environment variables:**
   Set `DATABASE_URL` and `JWT_SECRET_KEY` (or copy `.env.example` to `.env`):
   ```env
   DATABASE_URL=mysql+pymysql://root:your_password@127.0.0.1:3306/ledger_db
   JWT_SECRET_KEY=replace-with-a-long-random-secret
   ```
4. **Apply Alembic migrations and start the server:**
   ```bash
   alembic upgrade head
   uvicorn app.main:app --reload
   ```

## Running Tests

Ensure `ledger_test_db` exists in your local MySQL instance, then run:

```bash
python -m pytest -v
```

## API Workflow Example

```bash
# 1. Register a user
curl -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email": "arjun@example.com", "full_name": "Arjun", "password": "StrongPassword123"}'

# 2. Obtain a JWT access token
TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
  -d "username=arjun@example.com&password=StrongPassword123" | python -c "import sys, json; print(json.load(sys.stdin)['access_token'])")

# 3. Create an account with an initial deposit (500.00 INR = 50000 paise)
curl -X POST http://localhost:8000/accounts \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"holder_name": "Arjun Primary", "currency": "INR", "initial_deposit": 50000}'

# 4. Execute an idempotent transfer
curl -X POST http://localhost:8000/transfers \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: order-98421-attempt-1" \
  -H "Content-Type: application/json" \
  -d '{"from_account_id": 1, "to_account_id": 2, "amount": 5000}'

# 5. Fetch paginated ledger history
curl -X GET "http://localhost:8000/accounts/1/ledger?limit=10&offset=0" \
  -H "Authorization: Bearer $TOKEN"
```