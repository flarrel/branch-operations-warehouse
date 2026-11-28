"""Normalize CSV and JSON records into a transactionally staged batch."""

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter
from datetime import date
from urllib.request import urlopen

import psycopg
from psycopg.types.json import Jsonb

from .config import HOST, RUNTIME, SOURCE_PORT, connection_options
from .source import BRANCHES

IDENTIFIER = re.compile(r"[A-Z][A-Z0-9-]{0,39}\Z")
SOURCE_FIELDS = {
    "orders": ("branch", "order_id", "due_date", "qty", "unit_cents", "revision"),
    "receipts": ("branch", "receipt_id", "order_id", "received_on", "qty", "revision"),
}


def normalize(source, raw):
    if not isinstance(raw, dict) or set(raw) != set(SOURCE_FIELDS[source]):
        raise ValueError("unexpected fields")
    row = dict(raw)
    if row["branch"] not in BRANCHES:
        raise ValueError("unknown branch")
    for key in ("order_id", "receipt_id"):
        if key in row and (not isinstance(row[key], str) or not IDENTIFIER.fullmatch(row[key])):
            raise ValueError(f"invalid {key}")
    for key in ("due_date", "received_on"):
        if key in row:
            try:
                row[key] = date.fromisoformat(row[key]).isoformat()
            except (ValueError, TypeError):
                raise ValueError(f"invalid {key}") from None
    for key in ("qty", "unit_cents", "revision"):
        if key in row:
            value = row[key]
            if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
                value = int(value)
            if type(value) is not int or not 0 < value <= 2_147_483_647:
                raise ValueError(f"invalid {key}")
            row[key] = value
    return row


def staged_rows(source, rows):
    valid, prepared = {}, []
    identifier = "order_id" if source == "orders" else "receipt_id"
    for number, raw in enumerate(rows, 1):
        try:
            row = normalize(source, raw)
        except ValueError as err:
            prepared.append((number, raw, str(err), None))
            continue
        key = (row["branch"], row[identifier])
        if key in valid:
            previous = valid[key]
            if row == previous:
                prepared.append((number, row, "duplicate source key", None))
            else:
                prepared.append((number, row, "conflicting source key", key))
        else:
            valid[key] = row
            prepared.append((number, row, None, key))
    conflicts = {key for _, _, issue, key in prepared if issue == "conflicting source key"}
    for number, row, issue, key in prepared:
        yield source, number, Jsonb(row), "conflicting source key" if key in conflicts else issue


def stage(batch_id, order_rows, receipt_rows):
    payload = json.dumps([order_rows, receipt_rows], sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode()).hexdigest()
    rows = [*staged_rows("orders", order_rows), *staged_rows("receipts", receipt_rows)]
    with psycopg.connect(**connection_options()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO ingest.batch (batch_id, fingerprint) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING RETURNING batch_id",
            (batch_id, digest),
        )
        if cur.fetchone():
            cur.executemany(
                "INSERT INTO ingest.input_row (batch_id, source, row_no, payload, issue) "
                "VALUES (%s, %s, %s, %s, %s)",
                [(batch_id, *row) for row in rows],
            )
        else:
            cur.execute("SELECT fingerprint FROM ingest.batch WHERE batch_id = %s", (batch_id,))
            if cur.fetchone()[0] != digest:
                raise ValueError(f"batch {batch_id} already exists with different content")
    return dict(Counter("staged" if issue is None else "source_rejected" for *_, issue in rows))


def load(batch_id):
    with (RUNTIME / "fixtures" / f"{batch_id}-orders.csv").open(
        encoding="utf-8", newline=""
    ) as file:
        reader = csv.reader(file)
        fields = SOURCE_FIELDS["orders"]
        if tuple(next(reader, ())) != fields:
            raise ValueError("unexpected purchase-order CSV header")
        order_rows = [
            dict(zip(fields, values)) if len(values) == len(fields) else {"_values": values}
            for values in reader
        ]
    with urlopen(f"http://{HOST}:{SOURCE_PORT}/receipts/{batch_id}", timeout=5) as response:
        receipt_rows = json.load(response)
    if not isinstance(receipt_rows, list):
        raise ValueError("receipt API must provide a list of rows")
    return stage(batch_id, order_rows, receipt_rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batch", choices=("initial", "correction"))
    args = parser.parse_args()
    print(json.dumps({"batch": args.batch, **load(args.batch)}, sort_keys=True))
