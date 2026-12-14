from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker

from app.database import Base, engine, get_db
from app.main import app
from app import models

TEST_DATABASE_URL = engine.url.set(database="ledger_test_db")
test_engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture(autouse=True)
def setup_database():
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield
    app.dependency_overrides.clear()


def test_single_transfer_deducts_exact_amount():
    client = TestClient(app)
    acc1 = client.post("/accounts", json={"holder_name": "Arjun", "initial_deposit": 50000}).json()
    acc2 = client.post("/accounts", json={"holder_name": "Meera", "initial_deposit": 10000}).json()

    res = client.post(
        "/transfers",
        headers={"Idempotency-Key": "test-exact-01"},
        json={"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 5000},
    )
    assert res.status_code == 201

    updated_acc1 = client.get(f"/accounts/{acc1['id']}").json()
    updated_acc2 = client.get(f"/accounts/{acc2['id']}").json()
    assert updated_acc1["balance"] == 45000
    assert updated_acc2["balance"] == 15000


def test_idempotent_retry_does_not_double_charge():
    client = TestClient(app)
    acc1 = client.post("/accounts", json={"holder_name": "Arjun", "initial_deposit": 50000}).json()
    acc2 = client.post("/accounts", json={"holder_name": "Meera", "initial_deposit": 10000}).json()

    payload = {"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 5000}
    headers = {"Idempotency-Key": "retry-key-99"}

    first = client.post("/transfers", headers=headers, json=payload)
    second = client.post("/transfers", headers=headers, json=payload)

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["transaction_id"] == second.json()["transaction_id"]
    assert client.get(f"/accounts/{acc1['id']}").json()["balance"] == 45000


def test_idempotency_key_payload_mismatch_returns_422():
    client = TestClient(app)
    acc1 = client.post("/accounts", json={"holder_name": "Arjun", "initial_deposit": 50000}).json()
    acc2 = client.post("/accounts", json={"holder_name": "Meera", "initial_deposit": 10000}).json()

    headers = {"Idempotency-Key": "conflict-key-01"}
    res1 = client.post(
        "/transfers",
        headers=headers,
        json={"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 5000},
    )
    res2 = client.post(
        "/transfers",
        headers=headers,
        json={"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 7000},
    )

    assert res1.status_code == 201
    assert res2.status_code == 422


def test_concurrent_transfers_prevent_overdraft_and_reconcile():
    setup_client = TestClient(app)
    acc1 = setup_client.post("/accounts", json={"holder_name": "Arjun", "initial_deposit": 10000}).json()
    acc2 = setup_client.post("/accounts", json={"holder_name": "Meera", "initial_deposit": 0}).json()

    def send_transfer(idx: int):
        thread_client = TestClient(app)
        return thread_client.post(
            "/transfers",
            headers={"Idempotency-Key": f"concurrent-key-{idx}"},
            json={"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 4000},
        )

    with ThreadPoolExecutor(max_workers=5) as executor:
        responses = list(executor.map(send_transfer, range(5)))

    status_codes = [r.status_code for r in responses]
    assert status_codes.count(201) == 2
    assert status_codes.count(400) == 3

    # Double-entry reconciliation check across the entire database
    db = TestingSessionLocal()
    try:
        total_account_balance = db.query(func.sum(models.Account.balance)).scalar()
        total_ledger_sum = db.query(func.sum(models.LedgerEntry.amount)).scalar()
        assert total_account_balance == 10000
        assert total_ledger_sum == 10000

        transfer_ids = [
            t.id for t in db.query(models.Transaction).filter_by(reference_type="TRANSFER").all()
        ]
        for txn_id in transfer_ids:
            txn_entry_sum = (
                db.query(func.sum(models.LedgerEntry.amount))
                .filter(models.LedgerEntry.transaction_id == txn_id)
                .scalar()
            )
            assert txn_entry_sum == 0
    finally:
        db.close()