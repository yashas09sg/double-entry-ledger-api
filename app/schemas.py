from datetime import datetime
from pydantic import BaseModel, Field, ConfigDict


class AccountCreate(BaseModel):
    holder_name: str = Field(..., min_length=1, max_length=100)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    initial_deposit: int = Field(default=0, ge=0, description="Amount in paise/cents")


class AccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    holder_name: str
    currency: str
    balance: int
    created_at: datetime


class TransferCreate(BaseModel):
    from_account_id: int = Field(..., gt=0)
    to_account_id: int = Field(..., gt=0)
    amount: int = Field(..., gt=0, description="Transfer amount in paise/cents")


class TransferResponse(BaseModel):
    transaction_id: int
    from_account_id: int
    to_account_id: int
    amount: int
    status: str
    created_at: datetime


class LedgerEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    transaction_id: int
    account_id: int
    amount: int
    created_at: datetime