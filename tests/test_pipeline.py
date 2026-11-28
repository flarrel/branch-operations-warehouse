import subprocess
import unittest
from datetime import date

import psycopg

from warehouse import dashboard
from warehouse.config import connection_options
from warehouse.job import run
from warehouse.load import load, stage

AS_OF = date(2026, 1, 15)
BRANCHES = ("central", "north", "south")


def query(statement, role="branch_owner"):
    with psycopg.connect(**connection_options(role)) as conn:
        return conn.execute(statement).fetchall()


def snapshot():
    return query("""
        SELECT branch, order_id, ordered_qty, received_qty, open_qty, open_cents, overdue_cents
        FROM reporting.order_snapshot ORDER BY branch, order_id
    """)


def expected_snapshot():
    rows = []
    for branch in BRANCHES:
        for line in range(1, 41):
            received, remainder = ((0, 10), (5, 5), (10, 0), (3, 7))[line % 4]
            value = remainder * 1250
            rows.append((branch, f"PO-{line:03}", 10, received, remainder,
                         value, value if line <= 20 else 0))
    return rows


def card_rows(metabase, dashboard_id, name, **filters):
    layout = metabase.api("GET", f"/dashboard/{dashboard_id}")
    dashcard = next(card for card in layout["dashcards"] if card["card"]["name"] == name)
    result = metabase.api(
        "POST", f"/dashboard/{dashboard_id}/dashcard/{dashcard['id']}/card/{dashcard['card_id']}/query",
        {"parameters": [
            {"id": key, "type": dashboard.FILTERS[key][1], "value": value}
            for key, value in filters.items()
        ]},
    )
    if result["status"] != "completed":
        raise AssertionError(f"Metabase query failed: {result.get('error')}")
    return result["data"]["rows"]


class PipelineTest(unittest.TestCase):
    def test_load_reconcile_replay_and_recover(self):
        self.assertEqual(load("initial"), {"staged": 241, "source_rejected": 5})
        with self.assertRaisesRegex(ValueError, "different content"):
            stage("initial", [], [])
        run("initial", AS_OF)
        baseline = snapshot()
        self.assertEqual(baseline, expected_snapshot())
        self.assertEqual(query("""
            SELECT source_rows, rejected_rows, applied_orders, applied_receipts
            FROM ingest.job_run ORDER BY run_id
        """), [(246, 6, 120, 120)])
        self.assertEqual(query("""
            SELECT r.source, r.row_no, r.reason
            FROM ingest.rejection r WHERE r.batch_id = 'initial' ORDER BY r.source, r.row_no
        """), [
            ("orders", 121, "duplicate source key"),
            ("orders", 122, "invalid qty"),
            ("orders", 123, "invalid due_date"),
            ("receipts", 121, "duplicate source key"),
            ("receipts", 122, "invalid qty"),
            ("receipts", 123, "unknown order"),
        ])
        self.assertEqual(query("""
            SELECT cumulative_qty FROM reporting.receipt_timeline
            WHERE branch = 'north' AND order_id = 'PO-001' ORDER BY receipt_id
        """), [(2,), (5,)])
        self.assertEqual(query("""
            SELECT SUM(o.qty - r.qty) AS legacy_open_qty
            FROM warehouse.order_line o JOIN warehouse.receipt r USING (branch, order_id)
            WHERE o.branch = 'north' AND o.order_id = 'PO-001'
        """), [(15,)])
        self.assertEqual(baseline[40], ("north", "PO-001", 10, 5, 5, 6250, 6250))

        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            query("DELETE FROM reporting.order_snapshot RETURNING order_id", role="branch_reader")

        self.assertEqual(load("initial"), {"staged": 241, "source_rejected": 5})
        run("initial", AS_OF)
        self.assertEqual(snapshot(), baseline)
        self.assertEqual(query("""
            SELECT applied_orders, applied_receipts FROM ingest.job_run ORDER BY run_id DESC LIMIT 1
        """), [(0, 0)])

        metabase, overview, detail = dashboard.provision()
        self.assertEqual(card_rows(metabase, overview, "Open order lines"), [[90]])
        self.assertEqual(card_rows(metabase, overview, "Overdue value (USD)"), [[4125]])
        self.assertEqual(card_rows(metabase, overview, "Overdue value (USD)",
                                   branch=["north"], due_from="2026-01-11"), [[0]])
        detail_rows = card_rows(metabase, detail, "Receipt history",
                                branch=["north"], order_id=["PO-001"])
        self.assertEqual([(row[2], row[5]) for row in detail_rows],
                         [("R-001-1", 2), ("R-001-2", 5)])

        with self.assertRaises(subprocess.CalledProcessError):
            run("missing", AS_OF)
        self.assertEqual(snapshot(), baseline)
        self.assertEqual(load("correction"), {"staged": 1})
        # Passing an invalid report date fails after merging, which checks transaction rollback.
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "invalid snapshot date range"):
            with psycopg.connect(**connection_options()) as conn:
                conn.execute("CALL warehouse.run_batch('correction', NULL)")
        self.assertEqual(query("SELECT revision FROM warehouse.receipt "
                               "WHERE branch = 'north' AND receipt_id = 'R-001-2'"), [(1,)])
        self.assertEqual(snapshot(), baseline)
        run("correction", AS_OF)
        corrected = baseline.copy()
        corrected[40] = ("north", "PO-001", 10, 8, 2, 2500, 2500)
        self.assertEqual(snapshot(), corrected)
        self.assertEqual(card_rows(metabase, overview, "Overdue value (USD)"), [[4087.50]])
        self.assertEqual(card_rows(metabase, overview, "Overdue value (USD)",
                                   branch=["north"], due_through="2026-01-10"), [[1337.50]])
        run("initial", AS_OF)
        self.assertEqual(snapshot(), corrected)
        print("Verified 120 order lines, 120 receipts, 6 rejects, stable replay and failure rollback.")
        print("Correction changed one order and reduced dashboard overdue value from USD 4,125 to 4,087.50.")
