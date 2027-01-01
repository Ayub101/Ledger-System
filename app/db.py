import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql")
DEMO_TENANTS = (
    ("tenant-a", "Northbridge Advisory"),
    ("tenant-b", "Harbor Advisory"),
)
DEMO_CREDENTIALS = (
    ("tenant-a-demo-key", "tenant-a", "northbridge-importer", "writer"),
    ("tenant-a-support-key", "tenant-a", "northbridge-support", "support"),
    ("tenant-b-demo-key", "tenant-b", "harbor-importer", "writer"),
)


def key_digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(path, isolation_level=None, timeout=5, check_same_thread=False)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA recursive_triggers = ON")
        yield db
    finally:
        db.close()


@contextmanager
def write_transaction(db: sqlite3.Connection) -> Iterator[None]:
    # Acquire the SQLite writer slot before reading duplicate or reversal state.
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def initialize(path: Path, demo: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA.read_text())
        with write_transaction(db):
            for table in ("ledger_entries", "postings", "audit_events"):
                for operation in ("UPDATE", "DELETE"):
                    db.execute(f"""
                        CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                        BEFORE {operation} ON {table}
                        BEGIN SELECT RAISE(ABORT, 'ledger history is append-only'); END
                    """)
            if demo:
                db.executemany(
                    "INSERT OR IGNORE INTO tenants (id, name) VALUES (?, ?)",
                    DEMO_TENANTS,
                )
                db.executemany(
                    """INSERT OR IGNORE INTO credentials (key_hash, tenant_id, actor, role)
                       VALUES (?, ?, ?, ?)""",
                    [(key_digest(key), tenant, actor, role)
                     for key, tenant, actor, role in DEMO_CREDENTIALS],
                )
