from datetime import datetime
from pydantic import BaseModel, ConfigDict, EmailStr, Field


class UserCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=8, max_length=128)


class UserResponse(BaseModel):
    id: int
    email: EmailStr
    full_name: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class AccountCreate(BaseModel):
    holder_name: str = Field(..., min_length=1, max_length=100)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    initial_deposit: int = Field(default=0, ge=0)


class AccountResponse(BaseModel):
    id: int
    user_id: int
    holder_name: str
    currency: str
    balance: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class LedgerEntryResponse(BaseModel):
    id: int
    transaction_id: int
    account_id: int
    amount: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TransferCreate(BaseModel):
    from_account_id: int
    to_account_id: int
    amount: int = Field(..., gt=0)


class TransferResponse(BaseModel):
    transaction_id: int
    from_account_id: int
    to_account_id: int
    amount: int
    status: str
    created_at: datetime

class PaginatedLedgerResponse(BaseModel):
    total: int
    limit: int
    offset: int
    has_more: bool
    items: list[LedgerEntryResponse]    