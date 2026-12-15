"""Employee KPIs read live from Odoo: the figures of the five areas, the company filter (one company, a company with
its branches, all of them), an area the Odoo user cannot read, and the checks on what the page sends."""

from __future__ import annotations

import json
import re
import unittest
from urllib.parse import urlsplit

import httpx2 as httpx

from desk_engine.analysis.employee_kpis import (accounting_figures, company_tree, hours_between, inventory_figures,
                                                 manufacturing_figures, purchase_figures, sales_figures)

from .helpers import Harness
from .test_odoo_companies import BASE, LAST_MONTH_END, MoreThanOneCompany, TwoCompanies
from .test_odoo_open import _match

D1 = LAST_MONTH_END.replace(day=10).isoformat()
D2 = LAST_MONTH_END.replace(day=12).isoformat()
EARLIER = LAST_MONTH_END.replace(day=1).replace(year=LAST_MONTH_END.year - 1).isoformat()
ANN, BOB = [10, "Ann"], [11, "Bob"]


def _order(i: int, company: int, user: list, state: str, created: str, ordered: str, invoice: str, partner: int) -> dict:
    return {"id": i, "company_id": company, "user_id": user, "state": state, "create_date": created, "date_order": ordered,
            "invoice_status": invoice, "partner_id": [partner, f"Customer {partner}"]}


ORDERS = [
    _order(1, 1, ANN, "sale", f"{D1} 08:00:00", f"{D1} 10:00:00", "invoiced", 100),
    _order(2, 1, ANN, "sale", f"{D1} 08:00:00", f"{D1} 14:00:00", "no", 101),
    _order(3, 1, ANN, "sent", f"{D1} 08:00:00", f"{D1} 08:00:00", "no", 100),
    _order(4, 1, BOB, "sale", f"{D2} 09:00:00", f"{D2} 10:00:00", "invoiced", 102),
    _order(5, 2, BOB, "sale", f"{D2} 09:00:00", f"{D2} 12:00:00", "no", 103),
]
CONFIRMED = {1: f"{D1} 10:00:00", 2: f"{D1} 14:00:00", 4: f"{D2} 10:00:00", 5: f"{D2} 12:00:00"}
FIRST_ORDER = {100: f"{EARLIER} 09:00:00", 101: f"{D1} 10:00:00", 102: f"{D2} 10:00:00", 103: f"{D2} 12:00:00"}


class KpiOdoo(TwoCompanies):
    """The two-company Odoo of the other tests, with the sales data the KPI page reads. The external-id table is
    refused (an ordinary API user may not read it), so the message subtype is found by name; purchase is not served."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"bearer {self.key}":
            return httpx.Response(401, json="Invalid apikey")
        _, _, _, model, method = urlsplit(str(request.url)).path.split("/")
        body = json.loads(request.content)
        domain = body.get("domain", [])
        if model in ("ir.model.data", "purchase.order"):
            return httpx.Response(403, json="no access")
        if model == "mail.message.subtype":
            return httpx.Response(200, json=[{"id": 7}])
        if model == "mail.message":
            rows = [{"id": i, "model": "sale.order", "res_id": oid, "date": d, "subtype_id": 7}
                    for i, (oid, d) in enumerate(sorted(CONFIRMED.items(), key=lambda kv: kv[1]), start=1)]
            return httpx.Response(200, json=[{"res_id": r["res_id"], "date": r["date"]} for r in rows if _match(r, domain)])
        if model == "sale.order" and method == "search_read":
            return httpx.Response(200, json=[o for o in ORDERS if _match(o, domain)][body.get("offset", 0):][:body.get("limit", 80)])
        if model == "sale.order" and method == "formatted_read_group":
            wanted = next(v for f, op, v in domain if f == "partner_id")
            allowed = next(v for f, op, v in domain if f == "company_id")
            firsts = {}
            for o in ORDERS:
                if o["partner_id"][0] in wanted and o["company_id"] in allowed:
                    firsts[o["partner_id"][0]] = FIRST_ORDER[o["partner_id"][0]]
            return httpx.Response(200, json=[{"partner_id": [p, f"Customer {p}"], "date_order:min": d} for p, d in firsts.items()])
        return super().__call__(request)


class Figures(unittest.TestCase):
    def test_hours_are_positive_or_nothing(self) -> None:
        self.assertEqual(hours_between("2026-01-01 08:00:00", "2026-01-01 10:30:00"), 2.5)
        self.assertEqual(hours_between("2026-01-01 10:00:00", "2026-01-01 08:00:00"), 0.0)
        self.assertEqual(hours_between(None, "2026-01-01 08:00:00"), 0.0)
        self.assertEqual(hours_between("2026-01-01", "2026-01-01 08:00:00"), 0.0)   # a date alone is not a moment

    def test_the_branches_of_a_company(self) -> None:
        tree = [{"id": 1, "parent": None}, {"id": 2, "parent": 1}, {"id": 3, "parent": 2}, {"id": 4, "parent": None}]
        self.assertEqual(sorted(company_tree(tree, 1)), [1, 2, 3])
        self.assertEqual(company_tree(tree, 4), [4])
        self.assertEqual(company_tree(tree, 9), [])

    def test_sales(self) -> None:
        rows, overall = sales_figures(ORDERS, CONFIRMED, FIRST_ORDER, D1, D2)
        by = {r["employee"]: r for r in rows}
        self.assertEqual(by["Ann"], {"employee": "Ann", "quotations_count": 3, "avg_response_time_hours": 4.0,
                                     "new_customers": 1, "pct_sales_without_invoice": 50.0, "sales_drafts": 0})
        self.assertEqual(by["Bob"]["new_customers"], 2)
        self.assertEqual((overall["quotations_count"], overall["avg_response_time_hours"], overall["new_customers"]), (5, 3.0, 3))

    def test_drafts_are_counted_per_employee(self) -> None:
        draft = ORDERS[2] | {"state": "draft"}
        rows, overall = sales_figures([ORDERS[0], draft, draft | {"id": 9, "user_id": BOB}], CONFIRMED, FIRST_ORDER, D1, D2)
        by = {r["employee"]: r["sales_drafts"] for r in rows}
        self.assertEqual((by, overall["sales_drafts"]), ({"Ann": 1, "Bob": 1}, 2))
        mos = manufacturing_figures([{"id": 1, "user_id": ANN, "state": "draft", "create_date": None, "date_start": None}])
        self.assertEqual(mos[1]["mo_drafts"], 1)

    def test_a_quotation_nobody_confirmed_has_no_response_time(self) -> None:
        rows, overall = sales_figures([ORDERS[2]], {}, {}, D1, D2)
        self.assertEqual(rows[0]["avg_response_time_hours"], None)
        self.assertEqual(rows[0]["pct_sales_without_invoice"], None)

    def test_an_order_without_a_salesperson_is_not_anyones(self) -> None:
        rows, overall = sales_figures([ORDERS[0] | {"user_id": False}], CONFIRMED, FIRST_ORDER, D1, D2)
        self.assertEqual((rows, overall["quotations_count"]), ([], 0))

    def test_purchase(self) -> None:
        orders = [{"id": 1, "user_id": ANN, "state": "purchase", "create_date": "2026-01-01 08:00:00", "date_approve": "2026-01-01 12:00:00"},
                  {"id": 2, "user_id": ANN, "state": "draft", "create_date": "2026-01-01 08:00:00", "date_approve": False}]
        rows, overall = purchase_figures(orders)
        self.assertEqual(rows, [{"employee": "Ann", "po_count": 2, "avg_lead_time_hours": 4.0, "purchase_drafts": 1}])
        self.assertEqual(overall["po_count"], 2)

    def test_accounting_uses_when_odoo_logged_the_validation_not_the_accounting_date(self) -> None:
        moves = [{"id": 1, "invoice_user_id": ANN, "create_uid": BOB, "state": "posted", "create_date": "2026-01-01 08:00:00"},
                 {"id": 2, "invoice_user_id": False, "create_uid": BOB, "state": "draft", "create_date": "2026-01-01 08:00:00"}]
        rows, overall = accounting_figures(moves, {1: "2026-01-01 11:00:00"})
        by = {r["employee"]: r for r in rows}
        self.assertEqual(by["Ann"]["avg_confirm_time_hours"], 3.0)
        self.assertEqual((by["Bob"]["pct_unposted_invoices"], by["Bob"]["avg_confirm_time_hours"]), (100.0, None))
        self.assertEqual(overall["pct_unposted_invoices"], 50.0)
        self.assertEqual(overall["vendor_bills"], 0)
        self.assertEqual((by["Bob"]["accounting_drafts"], by["Ann"]["accounting_drafts"]), (1, 0))
        # no log at all: the average is unknown, not zero
        self.assertEqual(accounting_figures(moves[:1], {})[1]["avg_confirm_time_hours"], None)

    def test_vendor_bills_are_counted_with_the_invoices(self) -> None:
        moves = [{"id": 1, "invoice_user_id": False, "create_uid": BOB, "state": "posted", "move_type": "in_invoice",
                  "create_date": "2026-01-01 08:00:00"},
                 {"id": 2, "invoice_user_id": ANN, "create_uid": ANN, "state": "posted", "move_type": "out_invoice",
                  "create_date": "2026-01-01 08:00:00"},
                 {"id": 3, "invoice_user_id": False, "create_uid": BOB, "state": "draft", "move_type": "in_refund",
                  "create_date": "2026-01-01 08:00:00"}]
        rows, overall = accounting_figures(moves, {})
        by = {r["employee"]: r for r in rows}
        self.assertEqual((by["Bob"]["total_invoices"], by["Bob"]["vendor_bills"], by["Ann"]["vendor_bills"]), (2, 2, 0))
        self.assertEqual((overall["total_invoices"], overall["vendor_bills"]), (3, 2))

    def test_transfers_waiting_to_be_processed_include_the_ones_left_over_from_before_the_span(self) -> None:
        inside = {"id": 1, "user_id": ANN, "state": "assigned", "scheduled_date": "2026-01-05 12:00:00", "date_done": False,
                  "create_date": "2026-01-05 08:00:00", "move_ids": [1]}
        finished = inside | {"id": 2, "state": "done", "date_done": "2026-01-05 13:00:00"}
        left = {"id": 3, "user_id": ANN, "state": "confirmed", "move_ids": [2, 3]}
        stranger = {"id": 4, "user_id": BOB, "state": "waiting", "move_ids": []}
        rows, overall = inventory_figures([inside, finished], 7, [left, stranger])
        by = {r["employee"]: r for r in rows}
        # Ann: two transfers in the span (one still open) and one open from before, which is not counted among the span's
        self.assertEqual((by["Ann"]["total_pickings"], by["Ann"]["pickings_to_process"]), (2, 2))
        self.assertEqual((by["Bob"]["total_pickings"], by["Bob"]["pickings_to_process"]), (0, 1))
        self.assertEqual(by["Ann"]["moves_per_day"], round(2 / 7, 2))   # leftovers add no moves to the span
        self.assertEqual(overall["pickings_to_process"], 3)

    def test_inventory(self) -> None:
        picks = [{"id": 1, "user_id": ANN, "state": "done", "scheduled_date": "2026-01-02 12:00:00", "date_done": "2026-01-02 10:00:00",
                  "create_date": "2026-01-02 08:00:00", "move_ids": [1, 2, 3]},
                 {"id": 2, "user_id": ANN, "state": "done", "scheduled_date": "2026-01-02 12:00:00", "date_done": "2026-01-03 09:00:00",
                  "create_date": "2026-01-02 08:00:00", "move_ids": [4]},
                 {"id": 3, "user_id": False, "create_uid": BOB, "state": "assigned", "scheduled_date": "2026-01-03 12:00:00",
                  "date_done": False, "create_date": "2026-01-03 08:00:00", "move_ids": []}]
        rows, overall = inventory_figures(picks, 2)
        by = {r["employee"]: r for r in rows}
        self.assertEqual((by["Ann"]["pct_on_time_fulfillment"], by["Ann"]["moves_per_day"], by["Ann"]["avg_validation_time_hours"]),
                         (50.0, 2.0, 13.5))
        self.assertEqual((by["Bob"]["total_pickings"], by["Bob"]["pct_on_time_fulfillment"]), (1, None))   # nothing done yet
        self.assertEqual(overall["total_pickings"], 3)
        self.assertEqual((by["Ann"]["pickings_to_process"], by["Bob"]["pickings_to_process"]), (0, 1))   # Bob's is assigned
        self.assertEqual((by["Ann"]["inventory_drafts"], overall["inventory_drafts"]), (0, 0))
        self.assertEqual(inventory_figures([picks[2] | {"state": "draft"}], 1)[1]["inventory_drafts"], 1)

    def test_a_transfer_done_later_the_same_day_is_on_time_and_a_deadline_wins(self) -> None:
        base = {"id": 1, "user_id": ANN, "state": "done", "create_date": "2026-01-02 08:00:00", "move_ids": [],
                "scheduled_date": "2026-01-02 08:00:00", "date_done": "2026-01-02 17:00:00"}
        self.assertEqual(inventory_figures([base], 1)[1]["pct_on_time_fulfillment"], 100.0)
        late = base | {"date_done": "2026-01-03 01:00:00"}
        self.assertEqual(inventory_figures([late], 1)[1]["pct_on_time_fulfillment"], 0.0)
        # promised for later than it was scheduled: the deadline decides
        self.assertEqual(inventory_figures([late | {"date_deadline": "2026-01-03 12:00:00"}], 1)[1]["pct_on_time_fulfillment"], 100.0)

    def test_manufacturing(self) -> None:
        orders = [{"id": 1, "user_id": ANN, "state": "done", "create_date": "2026-01-01 08:00:00", "date_start": "2026-01-01 10:00:00"},
                  {"id": 2, "user_id": ANN, "state": "confirmed", "create_date": "2026-01-01 08:00:00", "date_start": "2026-01-01 06:00:00"}]
        rows, overall = manufacturing_figures(orders)
        self.assertEqual(rows, [{"employee": "Ann", "total_mo": 2, "pct_completed_mo": 50.0, "avg_processing_time_hours": 2.0, "mo_drafts": 0}])


class Labels(unittest.TestCase):
    """Every measure the engine sends has a label in the page (an untranslated key would show as raw text)."""

    def test_every_measure_has_a_label_and_a_translation(self) -> None:
        from pathlib import Path

        from desk_engine.analysis.employee_kpis import AREAS

        ui = Path(__file__).resolve().parents[2] / "ui" / "src"
        page = (ui / "pages" / "Kpi.tsx").read_text(encoding="utf-8")
        for area, metrics in AREAS.items():
            for key, _ in metrics:
                self.assertRegex(page, rf'\b{key}: N\("', f"{area}: {key} has no label in Kpi.tsx")
        labels = set(re.findall(r'N\("((?:[^"\\]|\\.)*)"\)', page))
        for lang in ("ar", "es", "fr"):
            table = (ui / "i18n" / f"{lang}.ts").read_text(encoding="utf-8")
            for label in labels:
                self.assertIn(f'"{label}":', table, f"{lang}: no translation of {label!r}")


class KpiPage(unittest.TestCase):
    """Through the API, with an Odoo of two companies (Beta Ltd is a branch of Acme Inc)."""

    def setUp(self) -> None:
        self.h = Harness()
        self.addCleanup(self.h.close)
        self.ws = self.h.setup_workspace(with_model=False)
        self.h.router.add("POST", BASE + "/", KpiOdoo())
        helper = MoreThanOneCompany("test_the_company_filter_reaches_the_overview_and_the_drill_down")
        helper.h, helper.ws = self.h, self.ws
        helper.connect()
        ds = helper.datasets(18)
        self.ledger = {n.split(" · ")[0].removeprefix("Odoo: "): d["id"] for n, d in ds.items() if n.endswith("General ledger")}

    def kpi(self, area: str, ledger: str | None = None, query: str = "", expect: int | None = 200) -> dict:
        q = f"from={D1}&to={D2}{query}" + (f"&ledger={self.ledger[ledger]}" if ledger else "")
        return self.h.api("GET", f"/api/w/{self.ws}/analysis/employee-kpis/{area}?{q}", expect=expect)

    @staticmethod
    def by(page: dict) -> dict:
        return {r["employee"]: r for r in page["employees"]}

    def test_all_companies(self) -> None:
        page = self.kpi("sales", "All companies")
        self.assertTrue(page["available"])
        self.assertEqual(sorted(page["companies"]), ["Acme Inc", "Beta Ltd"])
        by = self.by(page)
        self.assertEqual((by["Ann"]["quotations_count"], by["Ann"]["avg_response_time_hours"], by["Ann"]["new_customers"],
                          by["Ann"]["pct_sales_without_invoice"]), (3, 4.0, 1, 50.0))
        self.assertEqual((by["Bob"]["quotations_count"], by["Bob"]["avg_response_time_hours"], by["Bob"]["new_customers"]), (2, 2.0, 2))
        self.assertEqual(page["overall"]["quotations_count"], 5)
        self.assertEqual([r["employee"] for r in page["employees"]], ["Ann", "Bob"])   # busiest first
        self.assertEqual(page["weight"], "quotations_count")

    def test_the_company_filter_limits_what_is_read(self) -> None:
        acme = self.kpi("sales", "Acme Inc")
        self.assertEqual(acme["companies"], ["Acme Inc"])
        self.assertEqual((self.by(acme)["Bob"]["quotations_count"], self.by(acme)["Bob"]["pct_sales_without_invoice"]), (1, 0.0))
        beta = self.kpi("sales", "Beta Ltd")
        self.assertEqual(list(self.by(beta)), ["Bob"])
        self.assertEqual(self.by(beta)["Bob"]["avg_response_time_hours"], 3.0)
        # a company with its branches reads both
        group = self.kpi("sales", "Acme Inc + branches")
        self.assertEqual(sorted(group["companies"]), ["Acme Inc", "Beta Ltd"])
        self.assertEqual(group["overall"]["quotations_count"], 5)

    def test_the_span_limits_what_is_read(self) -> None:
        page = self.h.api("GET", f"/api/w/{self.ws}/analysis/employee-kpis/sales?from={D2}&to={D2}")
        self.assertEqual({r["employee"] for r in page["employees"]}, {"Bob"})
        self.assertEqual((page["from"], page["to"]), (D2, D2))

    def test_an_area_the_odoo_user_cannot_read_is_unavailable_not_an_error(self) -> None:
        page = self.kpi("purchase", "All companies")
        self.assertFalse(page["available"])
        self.assertTrue(page["reason"])
        self.assertEqual(page["employees"], [])

    def test_what_the_page_sends_is_checked(self) -> None:
        self.kpi("nonsense", expect=404)
        self.h.api("GET", f"/api/w/{self.ws}/analysis/employee-kpis/sales?from=2026-13-01", expect=422)
        self.h.api("GET", f"/api/w/{self.ws}/analysis/employee-kpis/sales?from={D2}&to={D1}", expect=422)
        self.h.api("GET", f"/api/w/{self.ws}/analysis/employee-kpis/sales?from=1900-01-01&to={D1}", expect=422)

    def test_a_workspace_without_odoo_is_told_to_connect_one(self) -> None:
        other = Harness()
        self.addCleanup(other.close)
        ws = other.setup_workspace(with_model=False)
        r = other.api("GET", f"/api/w/{ws}/analysis/employee-kpis/sales", expect=409)
        self.assertEqual(r["error"], "not_connected")


if __name__ == "__main__":
    unittest.main()
