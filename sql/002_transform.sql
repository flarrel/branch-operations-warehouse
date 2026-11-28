CREATE TABLE IF NOT EXISTS ingest.rejection (
    batch_id text NOT NULL,
    source text NOT NULL,
    row_no integer NOT NULL,
    reason text NOT NULL,
    PRIMARY KEY (batch_id, source, row_no),
    FOREIGN KEY (batch_id, source, row_no) REFERENCES ingest.input_row
);

CREATE TABLE IF NOT EXISTS ingest.processed_batch (
    batch_id text PRIMARY KEY REFERENCES ingest.batch
);

CREATE OR REPLACE VIEW ingest.order_input AS
SELECT r.batch_id, r.row_no, p.*
FROM ingest.input_row r
CROSS JOIN LATERAL jsonb_to_record(
    CASE WHEN r.source = 'orders' AND r.issue IS NULL THEN r.payload END
) AS p(branch text, order_id text, due_date date, qty integer, unit_cents integer, revision integer)
WHERE r.source = 'orders' AND r.issue IS NULL;

CREATE OR REPLACE VIEW ingest.receipt_input AS
SELECT r.batch_id, r.row_no, p.*
FROM ingest.input_row r
CROSS JOIN LATERAL jsonb_to_record(
    CASE WHEN r.source = 'receipts' AND r.issue IS NULL THEN r.payload END
) AS p(branch text, receipt_id text, order_id text, received_on date, qty integer, revision integer)
WHERE r.source = 'receipts' AND r.issue IS NULL;

CREATE OR REPLACE PROCEDURE reporting.refresh_snapshot(
    first_due date, last_due date, report_date date
)
LANGUAGE plpgsql
AS $$
BEGIN
    IF first_due IS NULL OR last_due IS NULL OR report_date IS NULL OR first_due > last_due THEN
        RAISE EXCEPTION 'invalid snapshot date range';
    END IF;
    PERFORM pg_advisory_xact_lock(7418231);
    DELETE FROM reporting.order_snapshot WHERE due_date BETWEEN first_due AND last_due;

    INSERT INTO reporting.order_snapshot
        (branch, order_id, due_date, as_of, ordered_qty, received_qty, open_qty, open_cents, overdue_cents)
    WITH receipts AS (
        SELECT branch, order_id, sum(qty) AS qty
        FROM warehouse.receipt
        WHERE received_on <= report_date
        GROUP BY branch, order_id
    ), balances AS (
        SELECT o.*, coalesce(r.qty, 0) AS received_qty,
               greatest(o.qty - coalesce(r.qty, 0), 0) AS open_qty
        FROM warehouse.order_line o LEFT JOIN receipts r USING (branch, order_id)
        WHERE o.due_date BETWEEN first_due AND last_due
    )
    SELECT branch, order_id, due_date, report_date, qty, received_qty, open_qty,
           open_qty * unit_cents,
           CASE WHEN due_date < report_date THEN open_qty * unit_cents ELSE 0 END
    FROM balances
    ON CONFLICT (branch, order_id) DO UPDATE
    SET due_date = excluded.due_date, as_of = excluded.as_of, ordered_qty = excluded.ordered_qty,
        received_qty = excluded.received_qty, open_qty = excluded.open_qty,
        open_cents = excluded.open_cents, overdue_cents = excluded.overdue_cents;
END;
$$;

CREATE OR REPLACE PROCEDURE warehouse.run_batch(requested_batch text, report_date date)
LANGUAGE plpgsql
AS $$
DECLARE
    order_count integer := 0;
    receipt_count integer := 0;
BEGIN
    PERFORM pg_advisory_xact_lock(7418231);
    IF NOT EXISTS (SELECT 1 FROM ingest.batch WHERE batch_id = requested_batch) THEN
        RAISE EXCEPTION 'batch % has not been staged', requested_batch;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM ingest.processed_batch WHERE batch_id = requested_batch) THEN
        INSERT INTO ingest.rejection
        SELECT batch_id, source, row_no, issue
        FROM ingest.input_row
        WHERE batch_id = requested_batch AND issue IS NOT NULL;

        INSERT INTO ingest.rejection
        SELECT i.batch_id, 'orders', i.row_no, 'conflicting order revision'
        FROM ingest.order_input i
        JOIN warehouse.order_line o USING (branch, order_id, revision)
        WHERE i.batch_id = requested_batch
          AND (i.due_date, i.qty, i.unit_cents) IS DISTINCT FROM (o.due_date, o.qty, o.unit_cents);

        INSERT INTO warehouse.order_line (branch, order_id, due_date, qty, unit_cents, revision, batch_id)
        SELECT branch, order_id, due_date, qty, unit_cents, revision, batch_id
        FROM ingest.order_input i
        WHERE batch_id = requested_batch AND NOT EXISTS (
            SELECT 1 FROM ingest.rejection x
            WHERE (x.batch_id, x.source, x.row_no) = (i.batch_id, 'orders', i.row_no)
        )
        ON CONFLICT (branch, order_id) DO UPDATE
        SET due_date = excluded.due_date, qty = excluded.qty, unit_cents = excluded.unit_cents,
            revision = excluded.revision, batch_id = excluded.batch_id
        WHERE excluded.revision > warehouse.order_line.revision;
        GET DIAGNOSTICS order_count = ROW_COUNT;

        INSERT INTO ingest.rejection
        SELECT i.batch_id, 'receipts', i.row_no,
            CASE WHEN o.order_id IS NULL THEN 'unknown order'
                 ELSE 'conflicting receipt revision' END
        FROM ingest.receipt_input i
        LEFT JOIN warehouse.order_line o USING (branch, order_id)
        LEFT JOIN warehouse.receipt r
          ON (i.branch, i.receipt_id, i.revision) = (r.branch, r.receipt_id, r.revision)
        WHERE i.batch_id = requested_batch AND (
            o.order_id IS NULL OR
            (r.receipt_id IS NOT NULL AND
             (i.order_id, i.received_on, i.qty) IS DISTINCT FROM (r.order_id, r.received_on, r.qty))
        );

        INSERT INTO warehouse.receipt (branch, receipt_id, order_id, received_on, qty, revision, batch_id)
        SELECT branch, receipt_id, order_id, received_on, qty, revision, batch_id
        FROM ingest.receipt_input i
        WHERE batch_id = requested_batch AND NOT EXISTS (
            SELECT 1 FROM ingest.rejection x
            WHERE (x.batch_id, x.source, x.row_no) = (i.batch_id, 'receipts', i.row_no)
        )
        ON CONFLICT (branch, receipt_id) DO UPDATE
        SET order_id = excluded.order_id, received_on = excluded.received_on, qty = excluded.qty,
            revision = excluded.revision, batch_id = excluded.batch_id
        WHERE excluded.revision > warehouse.receipt.revision;
        GET DIAGNOSTICS receipt_count = ROW_COUNT;

        INSERT INTO ingest.processed_batch VALUES (requested_batch);
    END IF;

    CALL reporting.refresh_snapshot('-infinity'::date, 'infinity'::date, report_date);
    INSERT INTO ingest.job_run
        (batch_id, as_of, source_rows, rejected_rows, applied_orders, applied_receipts)
    VALUES (requested_batch, report_date,
        (SELECT count(*) FROM ingest.input_row WHERE batch_id = requested_batch),
        (SELECT count(*) FROM ingest.rejection WHERE batch_id = requested_batch),
        order_count, receipt_count);
END;
$$;

CREATE OR REPLACE VIEW reporting.branch_summary AS
SELECT branch, due_date, as_of, count(*) FILTER (WHERE open_qty > 0) AS open_orders,
       sum(ordered_qty) AS ordered_qty, sum(received_qty) AS received_qty,
       sum(open_qty) AS open_qty, sum(open_cents) AS open_cents,
       sum(overdue_cents) AS overdue_cents
FROM reporting.order_snapshot
GROUP BY branch, due_date, as_of;

CREATE OR REPLACE VIEW reporting.receipt_timeline AS
SELECT branch, order_id, receipt_id, received_on, qty,
       sum(qty) OVER (
           PARTITION BY branch, order_id ORDER BY received_on, receipt_id
           ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
       ) AS cumulative_qty
FROM warehouse.receipt;
