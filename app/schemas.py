from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
OwnerName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
StoredMoney = Annotated[Decimal, Field(max_digits=18, decimal_places=2)]
OpeningMoney = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)]
MovingMoney = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=2)]
AccountState = Literal["ACTIVE", "FROZEN", "CLOSED"]
EntrySide = Literal["DEBIT", "CREDIT", "OPENING"]


class StrictPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AccountOpening(StrictPayload):
    owner_name: OwnerName
    currency: CurrencyCode = "USD"
    opening_balance: OpeningMoney = Decimal("0.00")


class AccountStateChange(StrictPayload):
    status: AccountState


class TransferOrder(StrictPayload):
    from_account_id: UUID
    to_account_id: UUID
    amount: MovingMoney
    currency: CurrencyCode = "USD"

    @model_validator(mode="after")
    def _forbid_self_transfer(self) -> "TransferOrder":
        if self.from_account_id == self.to_account_id:
            raise ValueError("from_account_id and to_account_id must be different accounts")
        return self


class AccountView(BaseModel):
    account_id: UUID
    owner_name: str
    currency: str
    balance: StoredMoney
    status: AccountState
    created_at: datetime
    updated_at: datetime


class LedgerLine(BaseModel):
    entry_id: UUID
    transfer_id: UUID | None
    account_id: UUID
    entry_type: EntrySide
    amount: StoredMoney
    balance_after: StoredMoney
    created_at: datetime


class TransferSummary(BaseModel):
    transfer_id: UUID
    idempotency_key: UUID
    from_account_id: UUID
    to_account_id: UUID
    amount: StoredMoney
    currency: str
    status: str
    created_at: datetime


class TransferReceipt(TransferSummary):
    entries: list[LedgerLine]


class ErrorEnvelope(BaseModel):
    error: str
    detail: str


class ClusterPulse(BaseModel):
    status: str
    gateway_node: int
    server_version: str
    attempts: int


class BookTotals(BaseModel):
    account_count: int
    total_balance: Decimal
    transfer_count: int
    total_debits: Decimal
    total_credits: Decimal
    total_opening: Decimal
