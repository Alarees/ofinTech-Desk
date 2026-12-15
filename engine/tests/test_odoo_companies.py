"""An Odoo database with several companies: every company the API user can open becomes a ledger of its own, plus
one that adds them up; the company filter (``?ledger=``) reaches every report; the overview answers for any span of
days or from the start of the ledger up to a date."""

from __future__ import annotations

import json
import time
import unittest
from datetime import date, timedelta
from urllib.parse import urlsplit

import httpx2 as httpx

from .helpers import Harness
from .test_odoo_open import OdooJson2, _match

BASE = "https://group.example.com"
ACCOUNTS = {1: ("400000", "Product Sales", "income"), 2: ("600000", "Office Expenses", "expense"),
            6: ("101401", "Bank", "asset_cash"), 7: ("121000", "Account Receivable", "asset_receivable"),
            8: ("110000", "Share Capital", "equity")}
COMPANIES = {1: "Acme Inc", 2: "Beta Ltd"}
LAST_MONTH_END = date.today().replace(day=1) - timedelta(days=1)
JAN = LAST_MONTH_END.replace(day=10).isoformat()
LATE = LAST_MONTH_END.replace(day=20).isoformat()
LINES = [  # company, date, account, balance (debit − credit)
    (1, JAN, 7, 10000.0), (1, JAN, 1, -10000.0), (1, LATE, 2, 1500.0), (1, LATE, 6, -1500.0),
    (1, JAN, 6, 50000.0), (1, JAN, 8, -50000.0),
    (2, JAN, 7, 4000.0), (2, JAN, 1, -4000.0), (2, LATE, 2, 500.0), (2, LATE, 6, -500.0),
    (2, JAN, 6, 2000.0), (2, JAN, 8, -2000.0)]


def _rec(i: int, line: tuple[int, str, int, float]) -> dict:
    comp, d, acc, bal = line
    return {"id": i + 1, "company_id": comp, "date": d, "account_id": acc, "balance": bal, "parent_state": "posted"}


class TwoCompanies:
    key = OdooJson2().key

    def __init__(self, allowed: tuple[int, ...] = (1, 2)) -> None:
        self.allowed = allowed

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"bearer {self.key}":
            return httpx.Response(401, json="Invalid apikey")
        _, _, _, model, method = urlsplit(str(request.url)).path.split("/")
        body = json.loads(request.content)
        domain = body.get("domain", [])
        if method == "context_get":
            return httpx.Response(200, json={"lang": "en_US"})
        if method == "search_read":
            if model == "res.company":
                # Beta Ltd is a branch of Acme Inc in Odoo's company tree
                # Beta Ltd is a branch of Acme Inc in Odoo's company tree, and closes its year a few days before
                # the last month's 20th, so its year starts on the 15th of that month (Acme's year is the calendar year)
                return httpx.Response(200, json=[{"id": c, "name": COMPANIES[c], "currency_id": [1, "USD"],
                                                  "parent_id": [1, COMPANIES[1]] if c == 2 else False,
                                                  "fiscalyear_last_day": 14 if c == 2 else 31,
                                                  "fiscalyear_last_month": str(LAST_MONTH_END.month) if c == 2 else "12"}
                                                 for c in self.allowed])
            if model == "account.account":
                return httpx.Response(200, json=[{"id": i, "code": c, "name": n, "account_type": t}
                                                 for i, (c, n, t) in ACCOUNTS.items()])
            if model == "account.move.line":
                rows = [_rec(i, ln) for i, ln in enumerate(LINES)]
                return httpx.Response(200, json=[
                    r | {"account_id": [r["account_id"], ACCOUNTS[r["account_id"]][1]], "move_id": [r["id"], f"M/{r['id']}"],
                         "move_name": f"M/{r['id']}", "journal_id": [1, "Misc"], "name": "line",
                         "debit": max(r["balance"], 0.0), "credit": max(-r["balance"], 0.0), "partner_id": False,
                         "analytic_distribution": False}
                    for r in rows if _match(r, domain)][body.get("offset", 0):][:body.get("limit", 80)])
            return httpx.Response(200, json=[])
        if method == "formatted_read_group":
            sums: dict[int, float] = {}
            for r in (_rec(i, ln) for i, ln in enumerate(LINES)):
                if _match(r, domain):
                    sums[r["account_id"]] = sums.get(r["account_id"], 0.0) + r["balance"]
            return httpx.Response(200, json=[{"account_id": [a, ACCOUNTS[a][1]], "balance:sum": v} for a, v in sums.items()])
        return httpx.Response(404, json=f"{model}.{method} not found")


class MoreThanOneCompany(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Harness()
        self.addCleanup(self.h.close)
        self.ws = self.h.setup_workspace(with_model=False)
        self.h.router.add("POST", BASE + "/", TwoCompanies())

    def connect(self, **extra) -> dict:
        return self.h.api("POST", f"/api/w/{self.ws}/connections/odoo",
                          json={"base_url": BASE, "api_key": TwoCompanies.key} | extra)

    def datasets(self, expected: int) -> dict[str, dict]:
        for _ in range(400):
            ds = {d["name"]: d for d in self.h.api("GET", f"/api/w/{self.ws}/datasets")}
            if len(ds) >= expected:
                return ds
            time.sleep(0.05)
        self.fail(f"only {len(ds)} datasets: {sorted(ds)}")

    def rows(self, ds: dict[str, dict], name: str) -> list:
        return self.h.api("GET", f"/api/w/{self.ws}/datasets/{ds[name]['id']}")["rows"]

    def test_every_company_is_a_ledger_and_one_adds_them_up(self) -> None:
        self.connect()
        ds = self.datasets(15)
        for name in ("Acme Inc", "Beta Ltd", "All companies"):
            self.assertIn(f"Odoo: {name} · General ledger", ds)
        revenue = {name: sum(-(r[6] - r[7]) if False else r[7] - r[6] for r in self.rows(ds, f"Odoo: {name} · General ledger")
                             if r[3] == "400000") for name in ("Acme Inc", "Beta Ltd", "All companies")}
        self.assertEqual(revenue, {"Acme Inc": 10000.0, "Beta Ltd": 4000.0, "All companies": 14000.0})
        entries = {r[1] for r in self.rows(ds, "Odoo: All companies · General ledger")}
        self.assertTrue(any(e.startswith("Acme Inc: ") for e in entries) and any(e.startswith("Beta Ltd: ") for e in entries))
        pl = {(r[1], r[2]): r[3] for r in self.rows(ds, "Odoo: All companies · Profit and loss") if r[0][:7] == JAN[:7]}
        self.assertEqual(pl[("Income", "400000 Product Sales")], 14000.0)

    def test_a_company_id_limits_the_connection_to_that_company(self) -> None:
        conn = self.connect(company_id=2)
        self.assertEqual(conn["config"]["scope"], "one")
        ds = self.datasets(5)
        time.sleep(0.5)
        self.assertEqual({n.split(" · ")[0] for n in self.datasets(5)}, {"Odoo: Beta Ltd"})
        self.assertEqual(len(ds), 5)

    def test_a_company_with_branches_is_also_a_ledger_with_them_added_up(self) -> None:
        self.connect()
        ds = self.datasets(18)
        group = "Odoo: Acme Inc + branches"
        self.assertIn(f"{group} · General ledger", ds)
        revenue = sum(r[7] - r[6] for r in self.rows(ds, f"{group} · General ledger") if r[3] == "400000")
        self.assertEqual(revenue, 14000.0)   # Acme's 10000 plus its branch Beta's 4000
        # the branch on its own is not a group, and the top company's own ledger is unchanged
        self.assertNotIn("Odoo: Beta Ltd + branches · General ledger", ds)
        own = sum(r[7] - r[6] for r in self.rows(ds, "Odoo: Acme Inc · General ledger") if r[3] == "400000")
        self.assertEqual(own, 10000.0)

    def test_the_company_filter_reaches_the_overview_and_the_drill_down(self) -> None:
        self.connect()
        ds = self.datasets(18)
        ids = {n.split(" · ")[0]: d["id"] for n, d in ds.items() if n.endswith("General ledger")}
        revenue = {}
        for name, did in ids.items():
            ov = self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={did}")
            self.assertEqual(ov["ledger"]["name"], f"{name} · General ledger")
            revenue[name] = ov["headline"]["revenue"]["ytd"] if False else sum(
                v for v in ov["headline"]["revenue"]["series"] if v)
        self.assertEqual(revenue, {"Odoo: Acme Inc": 10000.0, "Odoo: Beta Ltd": 4000.0,
                                   "Odoo: Acme Inc + branches": 14000.0, "Odoo: All companies": 14000.0})
        # the reports that are not given a ledger id by name follow ?ledger= all the same
        seen = {}
        for name, did in ids.items():
            st = self.h.api("GET", f"/api/w/{self.ws}/overview/statements?ledger={did}")
            seen[name] = st["ledger"]["name"]
        self.assertEqual(seen, {n: f"{n} · General ledger" for n in ids})


    def test_a_span_of_days_and_from_the_start(self) -> None:
        self.connect()
        ds = self.datasets(15)
        did = ds["Odoo: All companies · General ledger"]["id"]
        every = self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={did}&to={LAST_MONTH_END.isoformat()}")["period"]
        # from the start: Acme's year (from 1 January) and Beta's year (from the 15th of last month, so its
        # earlier 10th-of-the-month revenue is not in the group's figures)
        self.assertEqual((every["values"]["revenue"], every["values"]["expenses"], every["values"]["net_profit"]),
                         (10000.0, 2000.0, 8000.0))
        self.assertEqual(every["from"], date(LAST_MONTH_END.year, 1, 1).isoformat())
        self.assertEqual(every["by_company"], [["Acme Inc", date(LAST_MONTH_END.year, 1, 1).isoformat()],
                                               ["Beta Ltd", LAST_MONTH_END.replace(day=15).isoformat()]])
        early = self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={did}&from={JAN}&to={JAN}")["period"]
        self.assertEqual((early["values"]["revenue"], early["values"]["expenses"]), (14000.0, 0.0))
        late = self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={did}&from={LATE}&to={LATE}")["period"]
        self.assertEqual((late["values"]["revenue"], late["values"]["expenses"]), (0.0, 2000.0))
        self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={did}&from=2026-13-01", expect=422)
        self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={did}&from={LATE}&to={JAN}", expect=422)
        self.assertIsNone(self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={did}")["period"])

    def test_a_branch_from_the_start_is_its_own_year(self) -> None:
        self.connect()
        ds = self.datasets(18)
        beta = self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={ds['Odoo: Beta Ltd · General ledger']['id']}"
                          f"&to={LAST_MONTH_END.isoformat()}")["period"]
        self.assertEqual(beta["from"], LAST_MONTH_END.replace(day=15).isoformat())
        self.assertEqual((beta["values"]["revenue"], beta["values"]["expenses"]), (0.0, 500.0))
        group = self.h.api("GET", f"/api/w/{self.ws}/overview?ledger={ds['Odoo: Acme Inc + branches · General ledger']['id']}"
                           f"&to={LAST_MONTH_END.isoformat()}")["period"]
        self.assertEqual(group["values"]["revenue"], 10000.0)

    def test_the_picker_knows_the_tree(self) -> None:
        self.connect()
        self.datasets(18)
        rows = {r["name"]: r for r in self.h.api("GET", f"/api/w/{self.ws}/ledgers")["ledgers"]}
        self.assertEqual(rows["Odoo: Beta Ltd · General ledger"]["path"], ["Acme Inc", "Beta Ltd"])
        self.assertTrue(rows["Odoo: Acme Inc + branches · General ledger"]["group"])
        self.assertFalse(rows["Odoo: Beta Ltd · General ledger"]["group"])


if __name__ == "__main__":
    unittest.main()


class SectionAndNoteLines(unittest.TestCase):
    """An invoice's section headings and notes are lines of its text with no account and no amount: they are not
    journal items of the books, so the ledger import leaves them out instead of flagging them as lines without an account."""

    def test_the_ledger_import_leaves_out_sections_and_notes(self) -> None:
        import asyncio
        from datetime import date

        from desk_engine.connectors.odoo import OdooClient

        seen: list[list] = []
        rows = [{"id": 1, "date": "2026-06-06", "move_id": [7, "INV1/2026/00703"], "move_name": "INV1/2026/00703", "journal_id": [1, "Customer Invoices"],
                 "account_id": [10, "Sales"], "name": "Wheat", "debit": 0.0, "credit": 100.0, "partner_id": False, "analytic_distribution": False,
                 "display_type": "product"},
                {"id": 2, "date": "2026-06-06", "move_id": [7, "INV1/2026/00703"], "move_name": "INV1/2026/00703", "journal_id": [1, "Customer Invoices"],
                 "account_id": False, "name": "Truck 4412", "debit": 0.0, "credit": 0.0, "partner_id": False, "analytic_distribution": False,
                 "display_type": "line_note"}]

        class Client(OdooClient):
            def __init__(self) -> None:   # no connection: the reads below are answered here
                self.company_id = None

            async def _accounts(self) -> dict:
                return {10: {"code": "4000", "name": "Sales", "account_type": "income"}}

            async def call(self, model: str, method: str, **kw):
                if model == "account.move.line":
                    seen.append(kw["domain"])
                    # a server that ignores the domain: the import still drops the text lines
                    return rows
                return []

        out = asyncio.run(Client().journal_lines(date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual([ln["account"] for ln in out], ["Sales"])
        self.assertIn(("display_type", "not in", ["line_section", "line_note"]), seen[0])
