# Branch Operations Warehouse

Combine purchase orders and receiving events from separate branch systems. Operations staff can see what's still open, how much is overdue, and which receipts explain an order balance.

## Run locally

On Apple Silicon macOS, with Python 3.12, curl, and about 3.5 GB of available disk:

```sh
scripts/bootstrap
scripts/demo
```

Bootstrap downloads about 1.2 GB of pinned dependencies. The demo stages generated data, runs Apache Hop, starts Metabase and prints the dashboard URL. Get the generated local sign-in with:

```sh
../runtime/.venv/bin/python -m warehouse.dashboard --show-login
```

Filter by branch or due date. Click an order ID in **Orders to follow up** to see the order balance and receipt history. The default sample reports as of January 15, 2026.

## How it works

1. Python reads a purchase-order CSV and a local receipts JSON API. It validates source records and stages immutable batches in PostgreSQL.
2. Apache Hop calls a PostgreSQL procedure that records rejected rows, merges newer source revisions, and refreshes reporting in one transaction.
3. Metabase reads reporting views with a read-only account. Open quantities use receipts through the report date. An open quantity is overdue when its due date falls before that date.

The initial batch contains 246 rows across three branches. It loads 120 order lines and 120 receipts and rejects six rows. [Operating notes](docs/operations.md) cover the partial-receipt reporting fix, correction, and job recovery.

Run `scripts/verify` to exercise the pipeline and query the dashboard from a fresh, isolated state. To stop the demo services, run `../runtime/.venv/bin/python -m warehouse.runtime stop`.

All source records are generated. This is a local demonstration with sample data and one currency.
