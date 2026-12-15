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


def _auth_headers(client: TestClient, email: str, full_name: str, password: str = "StrongPass123") -> dict:
    reg_res = client.post(
        "/auth/register",
        json={"email": email, "full_name": full_name, "password": password},
    )
    assert reg_res.status_code == 201
    login_res = client.post(
        "/auth/login",
        data={"username": email, "password": password},
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_single_transfer_deducts_exact_amount():
    client = TestClient(app)
    arjun_headers = _auth_headers(client, "arjun@example.com", "Arjun")
    meera_headers = _auth_headers(client, "meera@example.com", "Meera")

    acc1 = client.post(
        "/accounts",
        headers=arjun_headers,
        json={"holder_name": "Arjun Primary", "initial_deposit": 50000},
    ).json()
    acc2 = client.post(
        "/accounts",
        headers=meera_headers,
        json={"holder_name": "Meera Primary", "initial_deposit": 10000},
    ).json()

    res = client.post(
        "/transfers",
        headers={**arjun_headers, "Idempotency-Key": "test-exact-01"},
        json={"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 5000},
    )
    assert res.status_code == 201

    updated_acc1 = client.get(f"/accounts/{acc1['id']}", headers=arjun_headers).json()
    updated_acc2 = client.get(f"/accounts/{acc2['id']}", headers=meera_headers).json()
    assert updated_acc1["balance"] == 45000
    assert updated_acc2["balance"] == 15000


def test_idempotent_retry_does_not_double_charge():
    client = TestClient(app)
    arjun_headers = _auth_headers(client, "arjun@example.com", "Arjun")
    meera_headers = _auth_headers(client, "meera@example.com", "Meera")

    acc1 = client.post(
        "/accounts",
        headers=arjun_headers,
        json={"holder_name": "Arjun Primary", "initial_deposit": 50000},
    ).json()
    acc2 = client.post(
        "/accounts",
        headers=meera_headers,
        json={"holder_name": "Meera Primary", "initial_deposit": 10000},
    ).json()

    payload = {"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 5000}
    headers = {**arjun_headers, "Idempotency-Key": "retry-key-99"}

    first = client.post("/transfers", headers=headers, json=payload)
    second = client.post("/transfers", headers=headers, json=payload)

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["transaction_id"] == second.json()["transaction_id"]
    assert client.get(f"/accounts/{acc1['id']}", headers=arjun_headers).json()["balance"] == 45000


def test_idempotency_key_payload_mismatch_returns_422():
    client = TestClient(app)
    arjun_headers = _auth_headers(client, "arjun@example.com", "Arjun")
    meera_headers = _auth_headers(client, "meera@example.com", "Meera")

    acc1 = client.post(
        "/accounts",
        headers=arjun_headers,
        json={"holder_name": "Arjun Primary", "initial_deposit": 50000},
    ).json()
    acc2 = client.post(
        "/accounts",
        headers=meera_headers,
        json={"holder_name": "Meera Primary", "initial_deposit": 10000},
    ).json()

    headers = {**arjun_headers, "Idempotency-Key": "conflict-key-01"}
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
    arjun_headers = _auth_headers(setup_client, "arjun@example.com", "Arjun")
    meera_headers = _auth_headers(setup_client, "meera@example.com", "Meera")

    acc1 = setup_client.post(
        "/accounts",
        headers=arjun_headers,
        json={"holder_name": "Arjun Primary", "initial_deposit": 10000},
    ).json()
    acc2 = setup_client.post(
        "/accounts",
        headers=meera_headers,
        json={"holder_name": "Meera Primary", "initial_deposit": 0},
    ).json()

    def send_transfer(idx: int):
        thread_client = TestClient(app)
        return thread_client.post(
            "/transfers",
            headers={**arjun_headers, "Idempotency-Key": f"concurrent-key-{idx}"},
            json={"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 4000},
        )

    with ThreadPoolExecutor(max_workers=5) as executor:
        responses = list(executor.map(send_transfer, range(5)))

    status_codes = [r.status_code for r in responses]
    assert status_codes.count(201) == 2
    assert status_codes.count(400) == 3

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


def test_unauthenticated_access_returns_401():
    client = TestClient(app)
    res = client.post("/accounts", json={"holder_name": "Anon", "initial_deposit": 1000})
    assert res.status_code == 401


def test_cross_user_access_and_transfer_return_403():
    client = TestClient(app)
    arjun_headers = _auth_headers(client, "arjun@example.com", "Arjun")
    mallory_headers = _auth_headers(client, "mallory@example.com", "Mallory")

    arjun_acc = client.post(
        "/accounts",
        headers=arjun_headers,
        json={"holder_name": "Arjun Vault", "initial_deposit": 50000},
    ).json()
    mallory_acc = client.post(
        "/accounts",
        headers=mallory_headers,
        json={"holder_name": "Mallory Wallet", "initial_deposit": 0},
    ).json()

    read_res = client.get(f"/accounts/{arjun_acc['id']}", headers=mallory_headers)
    assert read_res.status_code == 403

    steal_res = client.post(
        "/transfers",
        headers={**mallory_headers, "Idempotency-Key": "steal-attempt-01"},
        json={"from_account_id": arjun_acc["id"], "to_account_id": mallory_acc["id"], "amount": 10000},
    )
    assert steal_res.status_code == 403

def test_ledger_pagination_returns_bounded_pages_and_metadata():
    client = TestClient(app)
    arjun_headers = _auth_headers(client, "arjun@example.com", "Arjun")
    meera_headers = _auth_headers(client, "meera@example.com", "Meera")

    acc1 = client.post(
        "/accounts",
        headers=arjun_headers,
        json={"holder_name": "Arjun Primary", "initial_deposit": 50000},
    ).json()
    acc2 = client.post(
        "/accounts",
        headers=meera_headers,
        json={"holder_name": "Meera Primary", "initial_deposit": 0},
    ).json()

    for idx in range(4):
        res = client.post(
            "/transfers",
            headers={**arjun_headers, "Idempotency-Key": f"page-transfer-{idx}"},
            json={"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 1000},
        )
        assert res.status_code == 201

    page1 = client.get(f"/accounts/{acc1['id']}/ledger?limit=2&offset=0", headers=arjun_headers).json()
    page2 = client.get(f"/accounts/{acc1['id']}/ledger?limit=2&offset=2", headers=arjun_headers).json()
    page3 = client.get(f"/accounts/{acc1['id']}/ledger?limit=2&offset=4", headers=arjun_headers).json()

    assert page1["total"] == 5
    assert len(page1["items"]) == 2
    assert page1["has_more"] is True

    assert len(page2["items"]) == 2
    assert page2["has_more"] is True

    assert len(page3["items"]) == 1
    assert page3["has_more"] is False

    collected_ids = [item["id"] for item in page1["items"] + page2["items"] + page3["items"]]
    assert len(set(collected_ids)) == 5

    bad_limit = client.get(f"/accounts/{acc1['id']}/ledger?limit=101", headers=arjun_headers)
    bad_offset = client.get(f"/accounts/{acc1['id']}/ledger?offset=-1", headers=arjun_headers)
    assert bad_limit.status_code == 422
    assert bad_offset.status_code == 422


def test_ledger_filter_by_reference_type():
    client = TestClient(app)
    arjun_headers = _auth_headers(client, "arjun@example.com", "Arjun")
    meera_headers = _auth_headers(client, "meera@example.com", "Meera")

    acc1 = client.post(
        "/accounts",
        headers=arjun_headers,
        json={"holder_name": "Arjun Primary", "initial_deposit": 50000},
    ).json()
    acc2 = client.post(
        "/accounts",
        headers=meera_headers,
        json={"holder_name": "Meera Primary", "initial_deposit": 0},
    ).json()

    client.post(
        "/transfers",
        headers={**arjun_headers, "Idempotency-Key": "filter-transfer-01"},
        json={"from_account_id": acc1["id"], "to_account_id": acc2["id"], "amount": 2500},
    )

    transfers_only = client.get(
        f"/accounts/{acc1['id']}/ledger?reference_type=TRANSFER",
        headers=arjun_headers,
    ).json()
    deposits_only = client.get(
        f"/accounts/{acc1['id']}/ledger?reference_type=INITIAL_DEPOSIT",
        headers=arjun_headers,
    ).json()

    assert transfers_only["total"] == 1
    assert transfers_only["items"][0]["amount"] == -2500
    assert deposits_only["total"] == 1
    assert deposits_only["items"][0]["amount"] == 50000    