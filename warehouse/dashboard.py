"""Provision the local Metabase reports and their dashboard filters."""

import argparse
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .config import BI_PORT, HOST, connection_options
from .runtime import credentials

TITLE = "Branch operations"
DETAIL_TITLE = "Order line"
ADMIN_EMAIL = "operator@example.test"
FILTERS = {
    "branch": ("Branch", "string/=", "text"),
    "due_from": ("Due from", "date/single", "date"),
    "due_through": ("Due through", "date/single", "date"),
    "order_id": ("Order ID", "string/=", "text"),
}

DUE_FILTERS = ("branch", "due_from", "due_through")
PREDICATES = """
WHERE TRUE
[[AND branch = {{branch}}]]
[[AND due_date >= {{due_from}}]]
[[AND due_date <= {{due_through}}]]
"""
ORDER_LIST = '''
SELECT branch AS "Branch", order_id AS "Order ID", due_date AS "Due date",
       ordered_qty AS "Ordered", received_qty AS "Received", open_qty AS "Open",
       open_cents / 100.0 AS "Open value (USD)", overdue_cents / 100.0 AS "Overdue value (USD)"
FROM reporting.order_snapshot
'''
CARDS = {
    "Open order lines": ("scalar", "SELECT coalesce(sum(open_orders), 0) "
                        'AS "Open lines" FROM reporting.branch_summary ' + PREDICATES, DUE_FILTERS),
    "Overdue value (USD)": ("scalar", "SELECT coalesce(sum(overdue_cents), 0) / 100.0 "
                      'AS "Overdue value (USD)" FROM reporting.branch_summary ' + PREDICATES, DUE_FILTERS),
    "Open value by branch": ("bar", 'SELECT branch AS "Branch", sum(open_cents) / 100.0 '
                             'AS "Open value (USD)" FROM reporting.branch_summary ' + PREDICATES
                             + 'GROUP BY branch ORDER BY branch', DUE_FILTERS),
    "Orders to follow up": ("table", ORDER_LIST + PREDICATES
                            + "AND open_qty > 0 ORDER BY due_date, branch, order_id", DUE_FILTERS),
    "Order balance": ("table", ORDER_LIST + "WHERE TRUE [[AND branch = {{branch}}]] "
                       "[[AND order_id = {{order_id}}]] ORDER BY branch, order_id",
                       ("branch", "order_id")),
    "Receipt history": ("table", '''
        SELECT branch AS "Branch", order_id AS "Order ID", receipt_id AS "Receipt ID",
               received_on AS "Received on", qty AS "Quantity", cumulative_qty AS "Cumulative quantity"
        FROM reporting.receipt_timeline
        WHERE TRUE [[AND branch = {{branch}}]] [[AND order_id = {{order_id}}]]
        ORDER BY branch, order_id, received_on, receipt_id
    ''', ("branch", "order_id")),
}


class Metabase:
    def __init__(self):
        self.base = f"http://{HOST}:{BI_PORT}"
        self.session = None
        self.passwords = credentials()

    def api(self, method, route, payload=None):
        headers = {"Content-Type": "application/json"}
        if self.session:
            headers["X-Metabase-Session"] = self.session
        body = json.dumps(payload).encode() if payload is not None else None
        try:
            with urlopen(Request(self.base + "/api" + route, body, headers, method=method),
                         timeout=35) as response:
                data = response.read()
                return json.loads(data) if data else None
        except HTTPError as err:
            details = err.read().decode(errors="replace")
            for value in self.passwords.values():
                details = details.replace(value, "[redacted]")
            raise RuntimeError(f"Metabase {method} {route}: HTTP {err.code}: {details[:1000]}") from None

    def authenticate(self):
        session_properties = self.api("GET", "/session/properties")
        user = {"email": ADMIN_EMAIL, "password": self.passwords["metabase_password"]}
        if not session_properties.get("has-user-setup"):
            self.api("POST", "/setup", {
                "token": session_properties["setup-token"],
                "user": user | {"first_name": "Branch", "last_name": "Operator"},
                "prefs": {"site_name": "Branch reporting", "allow_tracking": False},
            })
        result = self.api("POST", "/session", {
            "username": user["email"], "password": user["password"]
        })
        self.session = result["id"]

    def upsert_named(self, route, payload):
        records = self.api("GET", route)
        if isinstance(records, dict):
            records = records["data"]
        existing = next((item for item in records if item["name"] == payload["name"]), None)
        if existing:
            return self.api("PUT", f"{route}/{existing['id']}", payload)
        return self.api("POST", route, payload)


def provision():
    metabase = Metabase()
    metabase.authenticate()
    db = connection_options("branch_reader")
    database = metabase.upsert_named("/database", {
        "name": "Branch warehouse",
        "engine": "postgres",
        "details": {
            "host": db["host"], "port": db["port"], "dbname": db["dbname"],
            "user": db["user"], "password": db["password"], "ssl": False,
        },
        "is_full_sync": False,
    })
    questions = {}
    for name, (display, query, filters) in CARDS.items():
        tags = {key: {"id": key, "name": key, "display-name": FILTERS[key][0], "type": FILTERS[key][2]}
                for key in filters}
        settings = {"graph.dimensions": ["Branch"], "graph.metrics": ["Open value (USD)"]}
        questions[name] = metabase.upsert_named("/card", {
            "name": name, "display": display,
            "visualization_settings": settings if display == "bar" else {},
            "dataset_query": {
                "database": database["id"], "type": "native",
                "native": {"query": query, "template-tags": tags},
            },
        })

    detail = configure(metabase, questions, DETAIL_TITLE, "Order balance and its receipt history.",
                       ("branch", "order_id"),
                       (("Order balance", 0, 0, 24, 5), ("Receipt history", 5, 0, 24, 8)))
    overview = configure(metabase, questions, TITLE,
                         "Follow up on open purchase orders and late receipts by branch.",
                         DUE_FILTERS,
                         (("Open order lines", 0, 0, 6, 5), ("Overdue value (USD)", 0, 6, 6, 5),
                          ("Open value by branch", 0, 12, 12, 5),
                          ("Orders to follow up", 5, 0, 24, 10)),
                         detail["id"])
    return metabase, overview["id"], detail["id"]


def configure(metabase, questions, name, description, filters, layout, detail_id=None):
    parameters = [{"id": key, "slug": key, "name": FILTERS[key][0], "type": FILTERS[key][1]}
                  for key in filters]
    dashboard = metabase.upsert_named("/dashboard", {
        "name": name, "description": description, "parameters": parameters,
    })
    dashboard_id = dashboard["id"]
    saved = metabase.api("GET", f"/dashboard/{dashboard_id}")
    existing = {card["card_id"]: card["id"] for card in saved.get("dashcards", [])}
    cards = []
    for index, (name, row, col, width, height) in enumerate(layout, 1):
        question = questions[name]
        card_id = question["id"]
        settings = {}
        if detail_id is not None and name == "Orders to follow up":
            settings = {"column_settings": {'["name","Order ID"]': {"click_behavior": {
                "type": "link", "linkType": "dashboard", "targetId": detail_id,
                "parameterMapping": {
                    key: {
                        "id": key, "source": {"type": "column", "id": column, "name": column},
                        "target": {"type": "parameter", "id": key},
                    }
                    for key, column in (("branch", "Branch"), ("order_id", "Order ID"))
                },
            }}}}
        cards.append({
            "id": existing.get(card_id, -index), "card_id": card_id,
            "row": row, "col": col, "size_x": width, "size_y": height,
            "visualization_settings": settings,
            "parameter_mappings": [{
                "parameter_id": key, "card_id": card_id, "target": ["variable", ["template-tag", key]],
            } for key in filters if key in CARDS[name][2]],
        })
    return metabase.api("PUT", f"/dashboard/{dashboard_id}", {
        "parameters": parameters, "dashcards": cards,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show-login", action="store_true", help="Print the generated local login")
    args = parser.parse_args()
    if args.show_login:
        print(ADMIN_EMAIL)
        print(credentials()["metabase_password"])
    else:
        client, dashboard_id, _ = provision()
        print(f"{client.base}/dashboard/{dashboard_id}")
