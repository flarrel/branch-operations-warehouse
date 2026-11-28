# Operating the warehouse

## Load and refresh

The fixture API and PostgreSQL must be running before staging a batch. Run these commands from the repository root after bootstrapping.

```sh
../runtime/.venv/bin/python -m warehouse.runtime start
../runtime/.venv/bin/python -m warehouse.load initial
../runtime/.venv/bin/python -m warehouse.job initial --as-of 2026-01-15
```

The loaders keep each batch's content fingerprint and input rows. The Hop workflow calls `warehouse.run_batch`, which applies a new batch, refreshes the reporting snapshot, and records the run in one transaction. A replay with identical contents updates the reporting snapshot and applies zero source rows. Changed content needs a new batch ID. A new revision of an existing source key replaces the previous value only when its revision is higher.

Inspect the latest run and any rejected rows as the warehouse owner.

```sql
SELECT batch_id, as_of, source_rows, rejected_rows, applied_orders, applied_receipts
FROM ingest.job_run ORDER BY run_id DESC;

SELECT source, row_no, reason
FROM ingest.rejection
WHERE batch_id = 'initial'
ORDER BY source, row_no;
```

## Investigate a discrepancy

An older report could join orders directly to receipt lines and sum the remaining quantity for each joined row.

```sql
SELECT sum(o.qty - r.qty) AS legacy_open_qty
FROM warehouse.order_line o
JOIN warehouse.receipt r USING (branch, order_id)
WHERE o.branch = 'north' AND o.order_id = 'PO-001';

SELECT ordered_qty, received_qty, open_qty, open_cents
FROM reporting.order_snapshot
WHERE branch = 'north' AND order_id = 'PO-001';
```

On the initial batch, the older query returns 15 for an order of 10 units with receipts of 2 and 3. The current report adds receipts at order grain first and returns 5 open units worth USD 62.50. The receipt history shows the deterministic cumulative totals of 2 and 5, using receipt ID to break same-day ties.

Apply the supplied correction to replace the second receipt quantity of 3 with 6.

```sh
../runtime/.venv/bin/python -m warehouse.load correction
../runtime/.venv/bin/python -m warehouse.job correction --as-of 2026-01-15
```

Refresh the dashboard. North's `PO-001` now has 2 open units worth USD 25.00. Total overdue value goes from USD 4,125 to USD 4,087.50. Replaying the initial batch keeps the corrected receipt.

## Recover a failed job

A refresh of an unstaged batch exits with a Hop error. Use the reported batch ID to check that the source load completed, then rerun the intended staged batch. A database failure during transformation rolls back the warehouse changes and snapshot together. Compare the latest successful run and dashboard totals before and after recovery.

Project runtime files live in the sibling `runtime/` directory. PostgreSQL, the source fixture API, and Metabase bind to loopback. Keep the generated local credentials in that directory. Metabase reads only the reporting schema. The Metabase application database uses local H2 for demonstration. The system is sized for small batches and the reporting snapshot reflects the current version of each receipt with a receipt date through the selected as-of date. It does not retain historical versions of every reporting snapshot.
