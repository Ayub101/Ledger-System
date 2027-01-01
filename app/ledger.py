import sqlite3
from calendar import monthrange
from datetime import UTC, date, datetime
from uuid import uuid4

from app.db import write_transaction
from app.schemas import EntryCreate, utc_today


class LedgerConflict(Exception):
    pass


class EntryNotFound(Exception):
    pass


class InvalidReversal(Exception):
    pass


def money(minor: int) -> str:
    units, cents = divmod(abs(minor), 100)
    sign = "-" if minor < 0 else ""
    return f"{sign}{units}.{cents:02d}"


def as_entry(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "client_ref": row["client_ref"],
        "related_client_ref": row["related_client_ref"],
        "transaction_type": row["kind"],
        "amount": money(row["amount_minor"]),
        "currency": row["currency"],
        "transaction_date": row["effective_date"],
        "recorded_at": row["recorded_at"],
        "idempotency_key": row["idempotency_key"],
        "external_reference": row["external_reference"],
        "reversal_of_id": row["reversal_of_id"],
    }


def get_entry(db: sqlite3.Connection, tenant: str, entry_id: str) -> sqlite3.Row:
    row = db.execute(
        "SELECT * FROM ledger_entries WHERE tenant_id = ? AND id = ?", (tenant, entry_id)
    ).fetchone()
    if row is None:
        raise EntryNotFound("Transaction not found")
    return row


def append(
    db: sqlite3.Connection,
    tenant: str,
    actor: str,
    fields: dict,
    postings: list[tuple[str, int, str]],
    reversal_of_id: str | None = None,
) -> dict:
    entry_id = str(uuid4())
    recorded_at = datetime.now(UTC).isoformat(timespec="microseconds")
    db.execute(
        """INSERT INTO ledger_entries (
               tenant_id, id, client_ref, related_client_ref, kind, amount_minor, currency,
               effective_date, recorded_at, idempotency_key, external_reference, reversal_of_id
           ) VALUES (
               :tenant_id, :id, :client_ref, :related_client_ref, :kind, :amount_minor, :currency,
               :effective_date, :recorded_at, :idempotency_key, :external_reference, :reversal_of_id
           )""",
        dict(fields, tenant_id=tenant, id=entry_id, recorded_at=recorded_at,
             reversal_of_id=reversal_of_id),
    )
    db.executemany(
        """INSERT INTO postings (
               tenant_id, entry_id, client_ref, currency, effective_date, delta_minor, category
           ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [
            (tenant, entry_id, client_ref, fields["currency"], fields["effective_date"], delta, category)
            for client_ref, delta, category in postings
        ],
    )
    db.execute(
        "INSERT INTO audit_events (tenant_id, entry_id, actor, action, recorded_at) VALUES (?, ?, ?, ?, ?)",
        (tenant, entry_id, actor, "ENTRY_REVERSED" if reversal_of_id else "ENTRY_CREATED", recorded_at),
    )
    return as_entry(get_entry(db, tenant, entry_id))


def create_entry(db: sqlite3.Connection, tenant: str, actor: str, payload: EntryCreate) -> tuple[dict, bool]:
    fields = {
        "client_ref": payload.client_ref,
        "related_client_ref": payload.related_client_ref,
        "kind": payload.transaction_type,
        "amount_minor": payload.amount_minor,
        "currency": payload.currency,
        "effective_date": payload.transaction_date.isoformat(),
        "idempotency_key": payload.idempotency_key,
        "external_reference": payload.external_reference,
    }
    with write_transaction(db):
        existing = db.execute(
            "SELECT * FROM ledger_entries WHERE tenant_id = ? AND idempotency_key = ?",
            (tenant, payload.idempotency_key),
        ).fetchone()
        if existing is not None:
            if any(existing[name] != value for name, value in fields.items()):
                raise LedgerConflict("Idempotency key is already in use with a different payload")
            return as_entry(existing), False

        if payload.external_reference is not None and db.execute(
            "SELECT 1 FROM ledger_entries WHERE tenant_id = ? AND external_reference = ?",
            (tenant, payload.external_reference),
        ).fetchone():
            raise LedgerConflict("External reference is already in use")

        kind = payload.transaction_type
        amount = payload.amount_minor
        if kind == "DEPOSIT":
            postings = [(payload.client_ref, amount, "INFLOW")]
        elif kind == "FEE":
            postings = [(payload.client_ref, -amount, "FEE")]
        else:
            postings = [(payload.client_ref, -amount, "OUTFLOW")]
            if payload.related_client_ref is not None:
                postings.append((payload.related_client_ref, amount, "INFLOW"))

        return append(db, tenant, actor, fields, postings), True


def reverse_entry(
    db: sqlite3.Connection, tenant: str, actor: str, entry_id: str, requested_date: date | None
) -> dict:
    with write_transaction(db):
        original = get_entry(db, tenant, entry_id)
        if original["reversal_of_id"] is not None:
            raise LedgerConflict("A reversal cannot itself be reversed")
        existing = db.execute(
            "SELECT * FROM ledger_entries WHERE tenant_id = ? AND reversal_of_id = ?",
            (tenant, entry_id),
        ).fetchone()
        if existing is not None:
            if requested_date and requested_date.isoformat() != existing["effective_date"]:
                raise LedgerConflict("Transaction already reversed on a different date")
            return as_entry(existing)

        effective = requested_date or utc_today()
        if not date.fromisoformat(original["effective_date"]) <= effective <= utc_today():
            raise InvalidReversal("Reversal date must be between the original effective date and today (UTC)")

        rows = db.execute(
            """SELECT client_ref, delta_minor, category FROM postings
               WHERE tenant_id = ? AND entry_id = ?""",
            (tenant, entry_id),
        )
        postings = [(row["client_ref"], -row["delta_minor"], row["category"]) for row in rows]
        fields = {name: original[name] for name in (
            "client_ref", "related_client_ref", "kind", "amount_minor", "currency"
        )}
        fields.update(effective_date=effective.isoformat(), idempotency_key=None, external_reference=None)
        return append(db, tenant, actor, fields, postings, entry_id)


def balance(db: sqlite3.Connection, tenant: str, client: str, currency: str, as_of: date) -> str:
    row = db.execute(
        """SELECT COALESCE(SUM(delta_minor), 0) FROM postings
           WHERE tenant_id = ? AND client_ref = ? AND currency = ? AND effective_date <= ?""",
        (tenant, client, currency, as_of.isoformat()),
    ).fetchone()
    return money(row[0])


def monthly_summary(db: sqlite3.Connection, tenant: str, client: str, currency: str, month: date) -> dict:
    month_end = month.replace(day=monthrange(month.year, month.month)[1])
    row = db.execute(
        """SELECT
               COALESCE(SUM(CASE WHEN category = 'INFLOW' THEN delta_minor END), 0) AS inflows,
               COALESCE(SUM(CASE WHEN category = 'OUTFLOW' THEN -delta_minor END), 0) AS outflows,
               COALESCE(SUM(CASE WHEN category = 'FEE' THEN -delta_minor END), 0) AS fees,
               COALESCE(SUM(delta_minor), 0) AS net_change
           FROM postings
           WHERE tenant_id = ? AND client_ref = ? AND currency = ?
             AND effective_date >= ? AND effective_date <= ?""",
        (tenant, client, currency, month.isoformat(), month_end.isoformat()),
    ).fetchone()
    return {name: money(row[name]) for name in row.keys()}


def history(db: sqlite3.Connection, tenant: str, client: str, limit: int, offset: int) -> list[dict]:
    rows = db.execute(
        """SELECT e.* FROM postings AS p
           JOIN ledger_entries AS e ON e.tenant_id = p.tenant_id AND e.id = p.entry_id
           WHERE p.tenant_id = ? AND p.client_ref = ?
           ORDER BY p.effective_date DESC, p.entry_id DESC LIMIT ? OFFSET ?""",
        (tenant, client, limit, offset),
    )
    return [as_entry(row) for row in rows]


def audit(db: sqlite3.Connection, tenant: str, limit: int, offset: int) -> list[dict]:
    rows = db.execute(
        """SELECT a.entry_id, a.actor, a.action, a.recorded_at, e.reversal_of_id
           FROM audit_events AS a
           JOIN ledger_entries AS e ON e.tenant_id = a.tenant_id AND e.id = a.entry_id
           WHERE a.tenant_id = ?
           ORDER BY a.recorded_at DESC, a.entry_id DESC LIMIT ? OFFSET ?""",
        (tenant, limit, offset),
    )
    return [dict(row) for row in rows]
