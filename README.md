# Branch Operations Warehouse

Branch Operations Warehouse combines purchase orders and receipts from separate branch systems. The Metabase dashboard shows open quantities, overdue value by branch, and the receipts behind each order balance.

## Run locally

On Apple Silicon macOS, with Python 3.12, curl, and about 3.5 GB of available disk:

```sh
scripts/bootstrap
scripts/demo
```

Bootstrap downloads about 1.2 GB of pinned dependencies. The startup script loads generated branch data, runs Apache Hop, and starts Metabase. It prints the dashboard URL. To retrieve the local sign-in, run:

```sh
../runtime/.venv/bin/python -m warehouse.dashboard --show-login
```

Filter by branch or due date. Click an order ID in **Orders to follow up** to see its balance and receipt history. The included data uses USD and reports as of January 15, 2026 by default.

## How it works

1. Python reads a purchase-order CSV and a local receipts JSON API. It validates source records and stages immutable batches in PostgreSQL.
2. Apache Hop calls a PostgreSQL procedure that records rejected rows, merges newer source revisions, and refreshes reporting in one transaction.
3. Metabase reads reporting views with a read-only account. Open quantities use receipts through the report date. An open quantity is overdue when its due date falls before that date.

The initial batch contains 246 rows across three branches. It loads 120 order lines and 120 receipts and rejects six rows. [Operating notes](docs/operations.md) cover the partial-receipt reporting fix, correction, and job recovery.

Run `scripts/verify` to check the pipeline and query the dashboard from a fresh, isolated state. To stop the local services, run `../runtime/.venv/bin/python -m warehouse.runtime stop`.
