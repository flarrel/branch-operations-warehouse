# Operating the warehouse

## Load and refresh

Start PostgreSQL and the local receipts API before staging a batch. Run these commands from the repository root after bootstrapping.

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

A direct join to receipt lines repeats the ordered quantity once per receipt. Compare that calculation with the order balance in the reporting snapshot.

```sql
SELECT sum(o.qty - r.qty) AS receipt_grain_open_qty
FROM warehouse.order_line o
JOIN warehouse.receipt r USING (branch, order_id)
WHERE o.branch = 'north' AND o.order_id = 'PO-001';

SELECT ordered_qty, received_qty, open_qty, open_cents
FROM reporting.order_snapshot
WHERE branch = 'north' AND order_id = 'PO-001';
```

On the initial batch, the direct join returns 15 for an order of 10 units with receipts of 2 and 3. The snapshot sums receipts per order before subtracting them and returns 5 open units worth USD 62.50. The receipt history shows cumulative totals of 2 and 5, using receipt ID to break same-day ties.

Apply the supplied correction to replace the second receipt quantity of 3 with 6.

```sh
../runtime/.venv/bin/python -m warehouse.load correction
../runtime/.venv/bin/python -m warehouse.job correction --as-of 2026-01-15
```

Refresh the dashboard. North's `PO-001` now has 2 open units worth USD 25.00. Total overdue value goes from USD 4,125 to USD 4,087.50. Replaying the initial batch keeps the corrected receipt.

## Recover a failed job

A refresh of an unstaged batch exits with a Hop error. Use the reported batch ID to check that the source load completed, then rerun the intended staged batch. A database failure during transformation rolls back the warehouse changes and snapshot together. Compare the latest successful run and dashboard totals before and after recovery.

The sibling `runtime/` directory holds service files and generated local credentials. PostgreSQL, the receipts API, and Metabase bind to loopback. Metabase stores its dashboard settings in local H2 and reads warehouse data through the reporting schema. The warehouse is sized for small batches. Each refresh uses the latest revision of receipts dated on or before the report date and replaces the previous snapshot.
