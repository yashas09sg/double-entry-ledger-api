import hashlib
import json
from fastapi import FastAPI, Depends, Header, HTTPException, Query, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.database import engine, Base, get_db
from app import auth, models, schemas

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Double-Entry Wallet & Ledger API")


def _hash_transfer_payload(payload: schemas.TransferCreate) -> str:
    canonical = json.dumps(
        {
            "from_account_id": payload.from_account_id,
            "to_account_id": payload.to_account_id,
            "amount": payload.amount,
        },
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@app.post("/auth/register", response_model=schemas.UserResponse, status_code=status.HTTP_201_CREATED)
def register_user(payload: schemas.UserCreate, db: Session = Depends(get_db)):
    normalized_email = payload.email.lower().strip()
    existing_user = db.query(models.User).filter(models.User.email == normalized_email).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")

    user = models.User(
        email=normalized_email,
        full_name=payload.full_name,
        hashed_password=auth.hash_password(payload.password),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@app.post("/auth/login", response_model=schemas.TokenResponse)
def login_user(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    normalized_email = form_data.username.lower().strip()
    user = db.query(models.User).filter(models.User.email == normalized_email).first()
    if not user or not auth.verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = auth.create_access_token(user_id=user.id)
    return schemas.TokenResponse(access_token=access_token)


@app.post("/accounts", response_model=schemas.AccountResponse, status_code=status.HTTP_201_CREATED)
def create_account(
    payload: schemas.AccountCreate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    account = models.Account(
        user_id=current_user.id,
        holder_name=payload.holder_name,
        currency=payload.currency.upper(),
        balance=payload.initial_deposit,
    )
    db.add(account)
    db.flush()

    if payload.initial_deposit > 0:
        txn = models.Transaction(reference_type="INITIAL_DEPOSIT", status="COMPLETED")
        db.add(txn)
        db.flush()

        credit_entry = models.LedgerEntry(
            transaction_id=txn.id,
            account_id=account.id,
            amount=payload.initial_deposit,
        )
        db.add(credit_entry)

    db.commit()
    db.refresh(account)
    return account


@app.get("/accounts/{account_id}", response_model=schemas.AccountResponse)
def get_account(
    account_id: int,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    account = db.query(models.Account).filter(models.Account.id == account_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    if account.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to access this account")
    return account


@app.get("/accounts/{account_id}/ledger", response_model=schemas.PaginatedLedgerResponse)
def get_account_ledger(
    account_id: int,
    limit: int = Query(default=20, ge=1, le=100, description="Max entries per page (1 to 100)"),
    offset: int = Query(default=0, ge=0, description="Number of entries to skip"),
    reference_type: str | None = Query(
        default=None,
        description="Optional filter by transaction type (INITIAL_DEPOSIT or TRANSFER)",
    ),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    account = db.query(models.Account).filter(models.Account.id == account_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    if account.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to access this ledger")

    query = db.query(models.LedgerEntry).filter(models.LedgerEntry.account_id == account_id)

    if reference_type:
        normalized_ref = reference_type.upper().strip()
        query = query.join(
            models.Transaction,
            models.LedgerEntry.transaction_id == models.Transaction.id,
        ).filter(models.Transaction.reference_type == normalized_ref)

    total = query.count()
    entries = (
        query.order_by(models.LedgerEntry.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return schemas.PaginatedLedgerResponse(
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(entries)) < total,
        items=entries,
    )


@app.post("/transfers", response_model=schemas.TransferResponse, status_code=status.HTTP_201_CREATED)
def create_transfer(
    payload: schemas.TransferCreate,
    idempotency_key: str = Header(..., min_length=1, max_length=128),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    if payload.from_account_id == payload.to_account_id:
        raise HTTPException(status_code=400, detail="Cannot transfer to the same account")

    request_hash = _hash_transfer_payload(payload)

    existing_record = (
        db.query(models.IdempotencyKey)
        .filter(models.IdempotencyKey.key == idempotency_key)
        .first()
    )
    if existing_record:
        if existing_record.request_hash != request_hash:
            raise HTTPException(
                status_code=422,
                detail="Idempotency-Key already used with different transfer parameters",
            )
        return schemas.TransferResponse.model_validate_json(existing_record.response_body)

    try:
        first_id, second_id = sorted([payload.from_account_id, payload.to_account_id])
        first_acc = (
            db.query(models.Account)
            .filter(models.Account.id == first_id)
            .with_for_update()
            .first()
        )
        second_acc = (
            db.query(models.Account)
            .filter(models.Account.id == second_id)
            .with_for_update()
            .first()
        )

        accounts_by_id = {acc.id: acc for acc in (first_acc, second_acc) if acc is not None}
        sender = accounts_by_id.get(payload.from_account_id)
        receiver = accounts_by_id.get(payload.to_account_id)

        if not sender or not receiver:
            raise HTTPException(status_code=404, detail="One or both accounts not found")

        if sender.user_id != current_user.id:
            raise HTTPException(status_code=403, detail="Not authorized to transfer from this account")

        if sender.currency != receiver.currency:
            raise HTTPException(status_code=400, detail="Currency mismatch between accounts")

        if sender.balance < payload.amount:
            raise HTTPException(status_code=400, detail="Insufficient funds")

        sender.balance -= payload.amount
        receiver.balance += payload.amount

        txn = models.Transaction(reference_type="TRANSFER", status="COMPLETED")
        db.add(txn)
        db.flush()

        debit_entry = models.LedgerEntry(
            transaction_id=txn.id,
            account_id=sender.id,
            amount=-payload.amount,
        )
        credit_entry = models.LedgerEntry(
            transaction_id=txn.id,
            account_id=receiver.id,
            amount=payload.amount,
        )
        db.add_all([debit_entry, credit_entry])

        response_data = schemas.TransferResponse(
            transaction_id=txn.id,
            from_account_id=sender.id,
            to_account_id=receiver.id,
            amount=payload.amount,
            status=txn.status,
            created_at=txn.created_at,
        )

        idem_record = models.IdempotencyKey(
            key=idempotency_key,
            request_hash=request_hash,
            transaction_id=txn.id,
            response_body=response_data.model_dump_json(),
        )
        db.add(idem_record)

        db.commit()
        return response_data

    except IntegrityError:
        db.rollback()
        concurrent_record = (
            db.query(models.IdempotencyKey)
            .filter(models.IdempotencyKey.key == idempotency_key)
            .first()
        )
        if concurrent_record:
            if concurrent_record.request_hash != request_hash:
                raise HTTPException(
                    status_code=422,
                    detail="Idempotency-Key already used with different transfer parameters",
                )
            return schemas.TransferResponse.model_validate_json(concurrent_record.response_body)
        raise
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise