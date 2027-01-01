import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.schemas import utc_today

NORTH = {"X-Tenant-API-Key": "tenant-a-demo-key"}
HARBOR = {"X-Tenant-API-Key": "tenant-b-demo-key"}
SUPPORT = {"X-Tenant-API-Key": "tenant-a-support-key"}


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "ledger.sqlite3"


@pytest.fixture
def client(db_path):
    with TestClient(create_app(db_path, demo=True)) as session:
        yield session


def movement(**changes):
    return {
        "client_ref": "client-01",
        "transaction_type": "DEPOSIT",
        "amount": "100.25",
        "currency": "USD",
        "transaction_date": "2025-01-10",
        "idempotency_key": "item-1",
    } | changes


def post(client, **changes):
    return client.post("/transactions", headers=NORTH, json=movement(**changes))


def balance(client, ref="client-01", headers=NORTH, **params):
    response = client.get(f"/clients/{ref}/balance", headers=headers, params=params)
    assert response.status_code == 200
    return response.json()["balance"]


@pytest.mark.parametrize("changes", [
    {"amount": "-2"},
    {"amount": "0"},
    {"amount": "0.001"},
    {"amount": 1.01},
    {"amount": "10000000000"},
    {"amount": "NaN"},
    {"amount": True},
    {"currency": "JPY"},
    {"transaction_date": "1704067200"},
    {"transaction_date": (utc_today() + timedelta(days=1)).isoformat()},
    {"client_ref": "   "},
    {"client_ref": "client/01"},
    {"transaction_type": "TRANSFER"},
    {"transaction_type": "TRANSFER", "related_client_ref": "client-01"},
    {"tenant_id": "tenant-b"},
])
def test_validation(client, changes):
    response = post(client, **changes)
    assert response.status_code == 422
    assert client.get("/audit", headers=NORTH).json() == []


def test_batch_validates_rows_independently_and_retries_without_double_counting(client):
    payload = {"rows": [
        movement(amount="0.10", external_reference="custodian-1"),
        {"client_ref": "missing-fields"},
        "bad row",
        movement(amount="0.20", idempotency_key="item-2"),
        movement(amount="4", idempotency_key="duplicate", external_reference="custodian-1"),
    ]}
    results = client.post("/transactions/batch", headers=NORTH, json=payload)
    assert results.status_code == 200
    assert [row["index"] for row in results.json()] == list(range(5))
    assert [row["status"] for row in results.json()] == ["created", "invalid", "invalid", "created", "conflict"]
    repeated = client.post("/transactions/batch", headers=NORTH, json=payload).json()
    assert [row["status"] for row in repeated] == ["replayed", "invalid", "invalid", "replayed", "conflict"]
    assert repeated[0]["transaction"] == results.json()[0]["transaction"]
    assert repeated[0]["transaction"]["reversal_of_id"] is None
    assert balance(client) == "0.30"
    assert len(client.get("/audit", headers=NORTH).json()) == 2
    oversized = client.post("/transactions/batch", headers=NORTH, json={"rows": [None] * 101})
    assert oversized.status_code == 422


def test_idempotency_payload_comparison_and_external_reference_scope(client):
    first = post(client, external_reference="feed-001")
    assert first.status_code == 201
    replay = post(client, external_reference="feed-001", amount="100.250", currency="usd")
    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert post(client, external_reference="feed-001", amount="10").status_code == 409
    assert post(client, external_reference="feed-001", idempotency_key="other").status_code == 409
    peer = client.post("/transactions", headers=HARBOR, json=movement(external_reference="feed-001"))
    assert peer.status_code == 201
    assert peer.json()["id"] != first.json()["id"]


def test_authentication_isolation_and_support_permissions(client):
    entry = post(client).json()
    url = f"/transactions/{entry['id']}"
    assert client.get(url).status_code == 401
    assert client.get(url, headers={"X-Tenant-API-Key": "bad"}).status_code == 401
    assert client.get(url, headers=HARBOR).status_code == 404
    assert client.post(f"{url}/reverse", headers=HARBOR).status_code == 404
    assert client.get("/audit", headers=HARBOR).json() == []
    assert client.get("/clients/client-01/transactions", headers=HARBOR).json() == []
    assert balance(client, headers=HARBOR) == "0.00"
    assert balance(client, headers=SUPPORT) == "100.25"
    for path in (url, "/audit", "/clients/client-01/transactions",
                 "/clients/client-01/monthly-summary?month=2025-01-01"):
        assert client.get(path, headers=SUPPORT).status_code == 403
    assert client.post("/transactions", headers=SUPPORT, json=movement()).status_code == 403


def test_balances_history_and_monthly_summary(client):
    assert post(client).status_code == 201
    assert post(client, transaction_type="WITHDRAWAL", amount="10", idempotency_key="withdrawal").status_code == 201
    fee = post(client, transaction_type="FEE", amount="1.20", idempotency_key="fee",
               transaction_date="2025-01-31").json()
    transfer = post(client, transaction_type="TRANSFER", amount="20", idempotency_key="transfer",
                    related_client_ref="client-02", transaction_date="2025-02-01").json()
    assert post(client, currency="EUR", amount="200", idempotency_key="euro").status_code == 201
    assert balance(client, as_of="2025-01-31") == "89.05"
    assert balance(client) == "69.05"
    assert balance(client, "client-02") == "20.00"
    assert balance(client, currency="EUR") == "200.00"
    recipient_history = client.get("/clients/client-02/transactions", headers=NORTH).json()
    assert [item["id"] for item in recipient_history] == [transfer["id"]]

    reversal = client.post(f"/transactions/{fee['id']}/reverse", headers=NORTH,
                           json={"transaction_date": "2025-02-02"})
    assert reversal.status_code == 200
    assert balance(client, as_of="2025-01-31") == "89.05"
    assert balance(client) == "70.25"
    report = "/clients/client-01/monthly-summary"
    january = client.get(report, headers=NORTH, params={"month": "2025-01-01"}).json()
    february = client.get(report, headers=NORTH, params={"month": "2025-02-01"}).json()
    assert (january["inflows"], january["outflows"], january["fees"], january["net_change"]) == (
        "100.25", "10.00", "1.20", "89.05",
    )
    assert (february["inflows"], february["outflows"], february["fees"], february["net_change"]) == (
        "0.00", "20.00", "-1.20", "-18.80",
    )
    assert client.get(report, headers=NORTH, params={"month": "2025-02-02"}).status_code == 422


def test_reversal_leaves_original_and_negates_both_transfer_postings(client, db_path):
    original = post(client, transaction_type="TRANSFER", related_client_ref="client-02").json()
    url = f"/transactions/{original['id']}"
    assert client.post(f"{url}/reverse", headers=NORTH, json={"transaction_date": "2025-01-09"}).status_code == 422
    first = client.post(f"{url}/reverse", headers=NORTH, json={"transaction_date": "2025-01-11"})
    assert first.status_code == 200
    assert first.json()["reversal_of_id"] == original["id"]
    assert client.post(f"{url}/reverse", headers=NORTH).json() == first.json()
    assert client.post(f"{url}/reverse", headers=NORTH, json={"transaction_date": "2025-01-12"}).status_code == 409
    assert client.post(f"/transactions/{first.json()['id']}/reverse", headers=NORTH).status_code == 409
    assert client.get(url, headers=NORTH).json() == original
    assert balance(client) == balance(client, "client-02") == "0.00"
    audit = client.get("/audit", headers=NORTH).json()
    assert [event["action"] for event in audit] == ["ENTRY_REVERSED", "ENTRY_CREATED"]
    assert audit[0]["actor"] == "northbridge-importer"
    assert audit[0]["reversal_of_id"] == original["id"]

    with connect(db_path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("UPDATE ledger_entries SET kind = 'FEE'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM postings")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("INSERT OR REPLACE INTO ledger_entries SELECT * FROM ledger_entries")


def test_entry_and_postings_roll_back_when_audit_insert_fails(client, db_path):
    with connect(db_path) as db:
        db.execute("""CREATE TRIGGER reject_audit BEFORE INSERT ON audit_events
                      BEGIN SELECT RAISE(ABORT, 'audit failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="audit failure"):
        post(client)

    with connect(db_path) as db:
        for table in ("ledger_entries", "postings", "audit_events"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        db.execute("DROP TRIGGER reject_audit")
    assert post(client).status_code == 201


def test_concurrent_creates_and_reversals_commit_once(client):
    def concurrent_requests(url, body):
        start = Barrier(4)

        def send():
            start.wait(timeout=10)
            return client.post(url, headers=NORTH, json=body)

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(send) for _ in range(4)]
            return [future.result(timeout=15) for future in futures]

    responses = concurrent_requests("/transactions", movement())
    assert sorted(response.status_code for response in responses) == [200, 200, 200, 201]
    ids = {response.json()["id"] for response in responses}
    assert len(ids) == 1
    assert balance(client) == "100.25"

    reversal_url = f"/transactions/{ids.pop()}/reverse"
    reversals = concurrent_requests(reversal_url, {})
    assert all(response.status_code == 200 for response in reversals)
    assert len({response.json()["id"] for response in reversals}) == 1
    assert balance(client) == "0.00"
    assert len(client.get("/audit", headers=NORTH).json()) == 2


def test_openapi_and_default_mode(db_path):
    with TestClient(create_app(db_path)) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/clients/client-01/balance", headers=NORTH).status_code == 401
        assert client.get("/docs").status_code == 200
        spec = client.get("/openapi.json").json()
        assert "/transactions/batch" in spec["paths"]
        assert spec["components"]["securitySchemes"]["APIKeyHeader"]["name"] == "X-Tenant-API-Key"
