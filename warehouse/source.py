"""Generate sample branch feeds and serve receipts over a loopback API."""

import argparse
import csv
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import HOST, RUNTIME, SOURCE_PORT

BRANCHES = ("north", "central", "south")
ORDER_FIELDS = ("branch", "order_id", "due_date", "qty", "unit_cents", "revision")


def generate(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    orders, receipts = [], []
    for branch in BRANCHES:
        for number in range(1, 41):
            order = f"PO-{number:03}"
            due = "2026-01-10" if number <= 20 else "2026-01-20"
            orders.append((branch, order, due, 10, 1250, 1))
            quantities = {0: (), 1: (2, 3), 2: (10,), 3: (3,)}[number % 4]
            for sequence, qty in enumerate(quantities, 1):
                receipts.append(
                    {
                        "branch": branch,
                        "receipt_id": f"R-{number:03}-{sequence}",
                        "order_id": order,
                        "received_on": "2026-01-09",
                        "qty": qty,
                        "revision": 1,
                    }
                )

    malformed_orders = [
        ("north", "PO-BAD", "2026-01-10", -1, 1250, 1),
        ("central", "PO-DATE", "not-a-date", 10, 1250, 1),
    ]
    malformed_receipts = [
        {**receipts[0], "receipt_id": "R-BAD", "qty": 0},
        {**receipts[0], "receipt_id": "R-ORPHAN", "order_id": "PO-999"},
    ]
    correction = [{"branch": "north", "receipt_id": "R-001-2", "order_id": "PO-001",
                   "received_on": "2026-01-09", "qty": 6, "revision": 2}]
    for batch, order_rows, receipt_rows in (
        ("initial", orders + [orders[0]] + malformed_orders,
         receipts + [receipts[0]] + malformed_receipts),
        ("correction", [], correction),
    ):
        with (directory / f"{batch}-orders.csv").open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(ORDER_FIELDS)
            writer.writerows(order_rows)
        (directory / f"{batch}-receipts.json").write_text(
            json.dumps(receipt_rows, indent=2) + "\n", encoding="utf-8"
        )


def serve(directory: Path) -> None:
    routes = {
        f"/receipts/{batch}": directory / f"{batch}-receipts.json"
        for batch in ("initial", "correction")
    }

    class ReceiptHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                payload = b'{"status":"ok"}'
            elif self.path in routes:
                payload = routes[self.path].read_bytes()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer((HOST, SOURCE_PORT), ReceiptHandler) as server:
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("generate", "serve"))
    args = parser.parse_args()
    if args.action == "generate":
        generate(RUNTIME / "fixtures")
    else:
        serve(RUNTIME / "fixtures")
