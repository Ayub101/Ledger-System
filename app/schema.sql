CREATE TABLE IF NOT EXISTS tenants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credentials (
    key_hash TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    actor TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('writer', 'support'))
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    id TEXT NOT NULL,
    client_ref TEXT NOT NULL,
    related_client_ref TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('DEPOSIT', 'WITHDRAWAL', 'FEE', 'TRANSFER')),
    amount_minor INTEGER NOT NULL CHECK (amount_minor BETWEEN 1 AND 999999999999),
    currency TEXT NOT NULL CHECK (currency IN ('USD', 'EUR', 'GBP')),
    effective_date TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    idempotency_key TEXT,
    external_reference TEXT,
    reversal_of_id TEXT,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, idempotency_key),
    UNIQUE (tenant_id, external_reference),
    UNIQUE (tenant_id, reversal_of_id),
    FOREIGN KEY (tenant_id, reversal_of_id) REFERENCES ledger_entries(tenant_id, id),
    CHECK (
        (kind = 'TRANSFER' AND related_client_ref IS NOT NULL AND related_client_ref <> client_ref)
        OR (kind <> 'TRANSFER' AND related_client_ref IS NULL)
    ),
    CHECK (
        (reversal_of_id IS NULL AND idempotency_key IS NOT NULL)
        OR (reversal_of_id IS NOT NULL AND idempotency_key IS NULL AND external_reference IS NULL)
    )
);

CREATE TABLE IF NOT EXISTS postings (
    tenant_id TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    client_ref TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (currency IN ('USD', 'EUR', 'GBP')),
    effective_date TEXT NOT NULL,
    delta_minor INTEGER NOT NULL CHECK (delta_minor <> 0),
    category TEXT NOT NULL CHECK (category IN ('INFLOW', 'OUTFLOW', 'FEE')),
    PRIMARY KEY (tenant_id, entry_id, client_ref),
    FOREIGN KEY (tenant_id, entry_id) REFERENCES ledger_entries(tenant_id, id)
);

CREATE INDEX IF NOT EXISTS postings_by_balance
    ON postings (tenant_id, client_ref, currency, effective_date);
CREATE INDEX IF NOT EXISTS postings_by_history
    ON postings (tenant_id, client_ref, effective_date DESC, entry_id DESC);

CREATE TABLE IF NOT EXISTS audit_events (
    tenant_id TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('ENTRY_CREATED', 'ENTRY_REVERSED')),
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, entry_id),
    FOREIGN KEY (tenant_id, entry_id) REFERENCES ledger_entries(tenant_id, id)
);

CREATE INDEX IF NOT EXISTS audit_by_recorded_at
    ON audit_events (tenant_id, recorded_at DESC, entry_id DESC);
