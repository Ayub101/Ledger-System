import os
import sqlite3
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import ValidationError

from app import ledger
from app.db import connect, initialize, key_digest
from app.schemas import (
    AuditRead, BalanceRead, BatchCreate, BatchResult, ClientRef, Currency, EntryCreate,
    EntryRead, ReversalCreate, SummaryRead, utc_today,
)

API_KEY = APIKeyHeader(name="X-Tenant-API-Key", auto_error=False)
PageSize = Annotated[int, Query(ge=1, le=100)]
PageOffset = Annotated[int, Query(ge=0, le=1_000_000)]


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    actor: str
    role: str


def validation_details(errors: list[dict]) -> list[dict]:
    return [{"loc": error["loc"], "msg": error["msg"], "type": error["type"]} for error in errors]


def create_app(db_path: Path, *, demo: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        initialize(db_path, demo)
        yield

    api = FastAPI(title="Tenant Ledger API", version="2.0.0", lifespan=lifespan)

    def get_db() -> Iterator[sqlite3.Connection]:
        with connect(db_path) as db:
            yield db

    DB = Annotated[sqlite3.Connection, Depends(get_db)]

    def authenticate(db: DB, key: Annotated[str | None, Depends(API_KEY)]) -> Principal:
        row = None
        if key:
            row = db.execute(
                "SELECT tenant_id, actor, role FROM credentials WHERE key_hash = ?", (key_digest(key),)
            ).fetchone()
        if row is None:
            raise HTTPException(401, "Missing or invalid API key")
        return Principal(**dict(row))

    Auth = Annotated[Principal, Depends(authenticate)]

    def writer(principal: Auth) -> Principal:
        if principal.role != "writer":
            raise HTTPException(403, "Writer access required")
        return principal

    Writer = Annotated[Principal, Depends(writer)]

    @api.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": validation_details(error.errors())})

    @api.exception_handler(ledger.LedgerConflict)
    async def conflict(_: Request, error: ledger.LedgerConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @api.exception_handler(ledger.EntryNotFound)
    async def missing_entry(_: Request, error: ledger.EntryNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @api.exception_handler(ledger.InvalidReversal)
    async def invalid_reversal(_: Request, error: ledger.InvalidReversal) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @api.exception_handler(sqlite3.OperationalError)
    async def database_error(_: Request, error: sqlite3.OperationalError) -> JSONResponse:
        error_code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if error_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return JSONResponse(
                status_code=503, content={"detail": "Ledger is busy. Retry the request."},
                headers={"Retry-After": "1"},
            )
        raise error

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.post("/transactions", response_model=EntryRead, status_code=201,
              responses={200: {"model": EntryRead, "description": "Idempotent replay"}}, tags=["Transactions"])
    def create(payload: EntryCreate, response: Response, db: DB, principal: Writer) -> dict:
        entry, created = ledger.create_entry(db, principal.tenant_id, principal.actor, payload)
        if not created:
            response.status_code = 200
        return entry

    @api.post("/transactions/batch", response_model=list[BatchResult],
              response_model_exclude_unset=True, tags=["Transactions"])
    def batch(payload: BatchCreate, db: DB, principal: Writer) -> list[BatchResult]:
        results = []
        for index, row in enumerate(payload.rows):
            try:
                entry, created = ledger.create_entry(
                    db, principal.tenant_id, principal.actor, EntryCreate.model_validate(row)
                )
            except ValidationError as error:
                results.append(BatchResult(index=index, status="invalid", errors=validation_details(error.errors())))
            except ledger.LedgerConflict as error:
                results.append(BatchResult(index=index, status="conflict", detail=str(error)))
            else:
                results.append(BatchResult(index=index, status="created" if created else "replayed", transaction=entry))
        return results

    @api.get("/transactions/{entry_id}", response_model=EntryRead, tags=["Transactions"])
    def transaction(entry_id: str, db: DB, principal: Writer) -> dict:
        return ledger.as_entry(ledger.get_entry(db, principal.tenant_id, entry_id))

    @api.post("/transactions/{entry_id}/reverse", response_model=EntryRead, tags=["Transactions"])
    def reverse(entry_id: str, db: DB, principal: Writer, payload: ReversalCreate | None = None) -> dict:
        effective_date = payload.transaction_date if payload else None
        return ledger.reverse_entry(db, principal.tenant_id, principal.actor, entry_id, effective_date)

    @api.get("/clients/{client_ref}/balance", response_model=BalanceRead, tags=["Clients"])
    def client_balance(client_ref: ClientRef, db: DB, principal: Auth,
                       currency: Currency = "USD", as_of: date | None = None) -> dict:
        cutoff = as_of or utc_today()
        if cutoff > utc_today():
            raise HTTPException(422, "as_of cannot be in the future")
        return {"client_ref": client_ref, "currency": currency, "as_of": cutoff,
                "balance": ledger.balance(db, principal.tenant_id, client_ref, currency, cutoff)}

    @api.get("/clients/{client_ref}/transactions", response_model=list[EntryRead], tags=["Clients"])
    def client_history(client_ref: ClientRef, db: DB, principal: Writer,
                       limit: PageSize = 50, offset: PageOffset = 0) -> list[dict]:
        return ledger.history(db, principal.tenant_id, client_ref, limit, offset)

    @api.get("/clients/{client_ref}/monthly-summary", response_model=SummaryRead, tags=["Clients"])
    def client_summary(client_ref: ClientRef, month: date, db: DB, principal: Writer,
                       currency: Currency = "USD") -> dict:
        if month.day != 1:
            raise HTTPException(422, "month must be the first day of the month (YYYY-MM-01)")
        return {"client_ref": client_ref, "currency": currency, "month": month,
                **ledger.monthly_summary(db, principal.tenant_id, client_ref, currency, month)}

    @api.get("/audit", response_model=list[AuditRead], tags=["Audit"])
    def tenant_audit(db: DB, principal: Writer, limit: PageSize = 50, offset: PageOffset = 0) -> list[dict]:
        return ledger.audit(db, principal.tenant_id, limit, offset)

    return api


DEMO_MODE = os.environ.get("LEDGER_DEMO") == "1"
DEFAULT_DB = "data/demo.sqlite3" if DEMO_MODE else "data/ledger.sqlite3"
app = create_app(Path(os.environ.get("LEDGER_DB_PATH", DEFAULT_DB)), demo=DEMO_MODE)
