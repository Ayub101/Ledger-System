from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Currency = Literal["USD", "EUR", "GBP"]
Kind = Literal["DEPOSIT", "WITHDRAWAL", "FEE", "TRANSFER"]
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ClientRef = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._~-]*$")
]


def utc_today() -> date:
    return datetime.now(UTC).date()


def parse_date(value: object) -> date:
    if isinstance(value, str) and len(value) == 10:
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            pass
        else:
            if parsed.isoformat() == value:
                return parsed
    raise ValueError("use an ISO date (YYYY-MM-DD)")


class EntryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_ref: ClientRef
    related_client_ref: ClientRef | None = None
    transaction_type: Kind
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: Currency
    transaction_date: date
    idempotency_key: Reference
    external_reference: Reference | None = None

    @field_validator("amount", mode="before")
    @classmethod
    def decimal_string_or_integer(cls, value: object) -> object:
        if isinstance(value, (float, bool)):
            raise ValueError("use a decimal string for fractional amounts")
        return value

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("transaction_date", mode="before")
    @classmethod
    def date_string(cls, value: object) -> date:
        return parse_date(value)

    @model_validator(mode="after")
    def check_movement(self) -> "EntryCreate":
        if self.transaction_date > utc_today():
            raise ValueError("transaction_date cannot be in the future")
        if self.transaction_type == "TRANSFER":
            if not self.related_client_ref or self.client_ref == self.related_client_ref:
                raise ValueError("a transfer requires a different destination client")
        elif self.related_client_ref is not None:
            raise ValueError("only transfers accept a destination client")
        return self

    @property
    def amount_minor(self) -> int:
        return int(self.amount * 100)


class BatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[Any] = Field(min_length=1, max_length=100)


class ReversalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transaction_date: date | None = None

    @field_validator("transaction_date", mode="before")
    @classmethod
    def date_string(cls, value: object) -> object:
        return None if value is None else parse_date(value)


class EntryRead(BaseModel):
    id: str
    client_ref: str
    related_client_ref: str | None
    transaction_type: Kind
    amount: str
    currency: Currency
    transaction_date: date
    recorded_at: datetime
    idempotency_key: str | None
    external_reference: str | None
    reversal_of_id: str | None


class RowError(BaseModel):
    loc: tuple[str | int, ...]
    msg: str
    type: str


class BatchResult(BaseModel):
    index: int
    status: Literal["created", "replayed", "invalid", "conflict"]
    transaction: EntryRead | None = None
    errors: list[RowError] | None = None
    detail: str | None = None


class BalanceRead(BaseModel):
    client_ref: str
    currency: Currency
    as_of: date
    balance: str


class SummaryRead(BaseModel):
    client_ref: str
    currency: Currency
    month: date
    inflows: str
    outflows: str
    fees: str
    net_change: str


class AuditRead(BaseModel):
    entry_id: str
    reversal_of_id: str | None
    actor: str
    action: Literal["ENTRY_CREATED", "ENTRY_REVERSED"]
    recorded_at: datetime
