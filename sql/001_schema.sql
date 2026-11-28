CREATE SCHEMA IF NOT EXISTS ingest;
CREATE SCHEMA IF NOT EXISTS warehouse;
CREATE SCHEMA IF NOT EXISTS reporting;

CREATE TABLE IF NOT EXISTS ingest.batch (
    batch_id text PRIMARY KEY,
    fingerprint text NOT NULL,
    staged_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ingest.input_row (
    batch_id text NOT NULL REFERENCES ingest.batch,
    source text NOT NULL CHECK (source IN ('orders', 'receipts')),
    row_no integer NOT NULL CHECK (row_no > 0),
    payload jsonb NOT NULL,
    issue text,
    PRIMARY KEY (batch_id, source, row_no)
);

CREATE TABLE IF NOT EXISTS warehouse.order_line (
    branch text NOT NULL,
    order_id text NOT NULL,
    due_date date NOT NULL,
    qty integer NOT NULL CHECK (qty > 0),
    unit_cents integer NOT NULL CHECK (unit_cents > 0),
    revision integer NOT NULL CHECK (revision > 0),
    batch_id text NOT NULL REFERENCES ingest.batch,
    PRIMARY KEY (branch, order_id)
);

CREATE TABLE IF NOT EXISTS warehouse.receipt (
    branch text NOT NULL,
    receipt_id text NOT NULL,
    order_id text NOT NULL,
    received_on date NOT NULL,
    qty integer NOT NULL CHECK (qty > 0),
    revision integer NOT NULL CHECK (revision > 0),
    batch_id text NOT NULL REFERENCES ingest.batch,
    PRIMARY KEY (branch, receipt_id),
    FOREIGN KEY (branch, order_id) REFERENCES warehouse.order_line
);

CREATE INDEX IF NOT EXISTS receipt_order ON warehouse.receipt (branch, order_id, received_on);
CREATE INDEX IF NOT EXISTS order_due ON warehouse.order_line (due_date, branch);

CREATE TABLE IF NOT EXISTS reporting.order_snapshot (
    branch text NOT NULL,
    order_id text NOT NULL,
    due_date date NOT NULL,
    as_of date NOT NULL,
    ordered_qty integer NOT NULL,
    received_qty bigint NOT NULL,
    open_qty bigint NOT NULL,
    open_cents bigint NOT NULL,
    overdue_cents bigint NOT NULL,
    PRIMARY KEY (branch, order_id)
);

CREATE TABLE IF NOT EXISTS ingest.job_run (
    run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id text NOT NULL REFERENCES ingest.batch,
    as_of date NOT NULL,
    source_rows integer NOT NULL,
    rejected_rows integer NOT NULL,
    applied_orders integer NOT NULL,
    applied_receipts integer NOT NULL,
    completed_at timestamptz NOT NULL DEFAULT now()
);
