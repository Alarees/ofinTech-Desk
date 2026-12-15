"""Employee performance KPIs, read live from the connected Odoo (read-only).

Five areas, each measured per employee over a span of days:

* ``sales``         quotations, hours from creating a quotation to confirming it, new customers, share of confirmed
                    orders with nothing invoiced, quotations still in draft;
* ``purchase``      purchase orders, hours from creating an order to approving it, orders still in draft;
* ``accounting``    customer invoices and vendor bills (with their credit notes), how many are vendor bills, share still
                    in draft (and how many), hours from creating to validating;
* ``inventory``     transfers, transfers waiting to be processed (also those left over from before the span), share done by the day it was due, stock moves per day, hours from creating to validating, transfers still in draft;
* ``manufacturing`` manufacturing orders, share completed, hours from creating to starting, orders still in draft.

The figures are counts and durations, so no currency is involved. Nothing is written to Odoo, and what an employee
sees is limited to what the API user of the connection may read: an area the user may not read (or whose Odoo app is
not installed) is reported as unavailable instead of failing the page.

The company filter of the app picks the Odoo companies: one company, a company with its branches, or all of them.
Times are those Odoo stores (UTC); a span is read as whole days of that clock.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..connectors.oauth import get_connection
from ..connectors.odoo import OdooClient
from ..data.store import get_dataset
from ..db import loads
from ..errors import Invalid, NotFound, UpstreamError

if TYPE_CHECKING:
    from ..app import Engine

PAGE = 1000
MAX_ROWS = 20000          # one area reads at most this many records; more is reported as ``truncated``
MAX_DAYS = 3660
CHUNK = 500
DEFAULT_DAYS = 30
TO_PROCESS = ("waiting", "confirmed", "assigned")   # transfers not done, not cancelled and not draft

# the measures of every area, in the order the page shows them: (key, kind). The first one weighs an employee.
AREAS: dict[str, list[tuple[str, str]]] = {
    "sales": [("quotations_count", "number"), ("avg_response_time_hours", "hours"), ("new_customers", "number"),
              ("pct_sales_without_invoice", "percent"), ("sales_drafts", "number")],
    "purchase": [("po_count", "number"), ("avg_lead_time_hours", "hours"), ("purchase_drafts", "number")],
    "accounting": [("total_invoices", "number"), ("vendor_bills", "number"), ("pct_unposted_invoices", "percent"),
                   ("avg_confirm_time_hours", "hours"), ("accounting_drafts", "number")],
    "inventory": [("total_pickings", "number"), ("pickings_to_process", "number"), ("pct_on_time_fulfillment", "percent"),
                  ("moves_per_day", "number"),
                  ("avg_validation_time_hours", "hours"), ("inventory_drafts", "number")],
    "manufacturing": [("total_mo", "number"), ("pct_completed_mo", "percent"), ("avg_processing_time_hours", "hours"), ("mo_drafts", "number")],
}


# --- small pure helpers (tested on their own) ----------------------------------------------------------------------


def _ts(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def hours_between(start: Any, end: Any) -> float:
    """Whole hours and fractions from ``start`` to ``end`` (Odoo datetimes); 0 when either is missing or the
    interval is not positive, so it is left out of an average."""
    a, b = _ts(start), _ts(end)
    if a is None or b is None:
        return 0.0
    h = (b - a).total_seconds() / 3600.0
    return round(h, 2) if h > 0 else 0.0


def _person(*values: Any) -> tuple[int, str] | None:
    """The first many2one value that names a user: ``[id, name]``."""
    for v in values:
        if isinstance(v, (list, tuple)) and len(v) == 2 and v[0]:
            return int(v[0]), str(v[1])
    return None


def _avg(total: float, n: int) -> float | None:
    return round(total / n, 2) if n else None


def _pct(part: int, whole: int) -> float | None:
    return round(part / whole * 100, 2) if whole else None


def _in_span(value: Any, d_from: str, d_to: str) -> bool:
    if not value or not isinstance(value, str):
        return False
    day = value[:10]
    return d_from <= day <= d_to


def _dt_span(field: str, d_from: str, d_to: str) -> list[Any]:
    return [(field, ">=", f"{d_from} 00:00:00"), (field, "<=", f"{d_to} 23:59:59")]


def _day_span(field: str, d_from: str, d_to: str) -> list[Any]:
    return [(field, ">=", d_from), (field, "<=", d_to)]


def company_tree(companies: list[dict[str, Any]], root: int) -> list[int]:
    """``root`` and every company below it in Odoo's company tree."""
    known = {c["id"] for c in companies}
    kids: dict[int, list[int]] = defaultdict(list)
    for c in companies:
        if c.get("parent") is not None:
            kids[c["parent"]].append(c["id"])
    out: list[int] = []
    todo = [root]
    while todo:
        x = todo.pop()
        if x in known and x not in out:
            out.append(x)
            todo.extend(kids.get(x, []))
    return out


# --- the measures: records in, one row per employee out -------------------------------------------------------------


def _by_employee(rows: list[dict[str, Any]], who: Any, blank: Any, add: Any) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    """Run ``add(acc, row)`` over the rows into one accumulator per employee and one for everybody."""
    people: dict[int, dict[str, Any]] = {}
    overall = blank()
    for row in rows:
        p = who(row)
        if p is None:
            continue
        acc = people.get(p[0])
        if acc is None:
            acc = people[p[0]] = blank() | {"employee": p[1]}
        add(acc, row)
        add(overall, row)
    return people, overall


def _sales_blank() -> dict[str, Any]:
    return {"quotations": 0, "confirmed": 0, "resp_sum": 0.0, "resp_n": 0, "no_invoice": 0, "partners": set(), "drafts": 0}


def sales_figures(orders: list[dict[str, Any]], confirmed_at: dict[int, str], first_order: dict[int, str],
                  d_from: str, d_to: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``orders``: sale.order rows of the span (not cancelled). ``confirmed_at``: order id → when it was confirmed.
    ``first_order``: customer id → the date of their first order of any employee (a new customer is one whose
    first order falls in the span)."""
    def add(acc: dict[str, Any], o: dict[str, Any]) -> None:
        acc["quotations"] += 1
        if o.get("state") == "draft":
            acc["drafts"] += 1
        if o.get("state") not in ("sale", "done"):
            return
        acc["confirmed"] += 1
        h = hours_between(o.get("create_date"), confirmed_at.get(o["id"]))
        if h:
            acc["resp_sum"] += h
            acc["resp_n"] += 1
        if o.get("invoice_status") == "no":
            acc["no_invoice"] += 1
        partner = o.get("partner_id")
        if isinstance(partner, (list, tuple)) and partner:
            acc["partners"].add(partner[0])

    def finish(acc: dict[str, Any]) -> dict[str, Any]:
        return {"quotations_count": acc["quotations"],
                "avg_response_time_hours": _avg(acc["resp_sum"], acc["resp_n"]),
                "new_customers": sum(1 for p in acc["partners"] if _in_span(first_order.get(p), d_from, d_to)),
                "pct_sales_without_invoice": _pct(acc["no_invoice"], acc["confirmed"]),
                "sales_drafts": acc["drafts"]}

    people, overall = _by_employee(orders, lambda o: _person(o.get("user_id")), _sales_blank, add)
    rows = [{"employee": a["employee"], **finish(a)} for a in people.values()]
    return rows, finish(overall)


def purchase_figures(orders: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    def blank() -> dict[str, Any]:
        return {"count": 0, "sum": 0.0, "n": 0, "drafts": 0}

    def add(acc: dict[str, Any], o: dict[str, Any]) -> None:
        acc["count"] += 1
        if o.get("state") == "draft":
            acc["drafts"] += 1
        if o.get("state") in ("purchase", "done"):
            h = hours_between(o.get("create_date"), o.get("date_approve"))
            if h:
                acc["sum"] += h
                acc["n"] += 1

    def finish(acc: dict[str, Any]) -> dict[str, Any]:
        return {"po_count": acc["count"], "avg_lead_time_hours": _avg(acc["sum"], acc["n"]),
                "purchase_drafts": acc["drafts"]}

    people, overall = _by_employee(orders, lambda o: _person(o.get("user_id")), blank, add)
    return [{"employee": a["employee"], **finish(a)} for a in people.values()], finish(overall)


def accounting_figures(moves: list[dict[str, Any]], validated_at: dict[int, str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``validated_at``: invoice id → when it was validated (the tracking message of Odoo). An invoice without one is
    left out of the average rather than guessed."""
    def blank() -> dict[str, Any]:
        return {"total": 0, "draft": 0, "bills": 0, "sum": 0.0, "n": 0}

    def add(acc: dict[str, Any], m: dict[str, Any]) -> None:
        acc["total"] += 1
        if str(m.get("move_type") or "").startswith("in_"):
            acc["bills"] += 1
        if m.get("state") == "draft":
            acc["draft"] += 1
        if m.get("state") == "posted":
            h = hours_between(m.get("create_date"), validated_at.get(m["id"]))
            if h:
                acc["sum"] += h
                acc["n"] += 1

    def finish(acc: dict[str, Any]) -> dict[str, Any]:
        return {"total_invoices": acc["total"], "vendor_bills": acc["bills"], "pct_unposted_invoices": _pct(acc["draft"], acc["total"]),
                "avg_confirm_time_hours": _avg(acc["sum"], acc["n"]), "accounting_drafts": acc["draft"]}

    people, overall = _by_employee(moves, lambda m: _person(m.get("invoice_user_id"), m.get("create_uid")), blank, add)
    return [{"employee": a["employee"], **finish(a)} for a in people.values()], finish(overall)


def inventory_figures(pickings: list[dict[str, Any]], days: int, backlog: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    def blank() -> dict[str, Any]:
        return {"total": 0, "todo": 0, "on_time": 0, "done": 0, "moves": 0, "sum": 0.0, "n": 0, "drafts": 0}

    def add(acc: dict[str, Any], p: dict[str, Any]) -> None:
        if p.get("_backlog"):   # left over from before the span: only waits to be processed
            acc["todo"] += 1
            return
        acc["total"] += 1
        if p.get("state") in TO_PROCESS:
            acc["todo"] += 1
        acc["moves"] += len(p.get("move_ids") or [])
        if p.get("state") == "draft":
            acc["drafts"] += 1
        if p.get("state") != "done":
            return
        acc["done"] += 1
        # on time = done on or before the day it was due (its deadline when it has one, else its scheduled day):
        # a transfer is planned for a day, and done an hour after the planned moment is not late
        done, due = _ts(p.get("date_done")), _ts(p.get("date_deadline") or p.get("scheduled_date"))
        if done and due and done.date() <= due.date():
            acc["on_time"] += 1
        h = hours_between(p.get("create_date"), p.get("date_done"))
        if h:
            acc["sum"] += h
            acc["n"] += 1

    def finish(acc: dict[str, Any]) -> dict[str, Any]:
        return {"total_pickings": acc["total"], "pickings_to_process": acc["todo"], "pct_on_time_fulfillment": _pct(acc["on_time"], acc["done"]),
                "moves_per_day": round(acc["moves"] / max(days, 1), 2),
                "avg_validation_time_hours": _avg(acc["sum"], acc["n"]),
                "inventory_drafts": acc["drafts"]}

    rows = pickings + [p | {"_backlog": True} for p in backlog or []]
    people, overall = _by_employee(rows, lambda p: _person(p.get("user_id"), p.get("create_uid")), blank, add)
    return [{"employee": a["employee"], **finish(a)} for a in people.values()], finish(overall)


def manufacturing_figures(orders: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    def blank() -> dict[str, Any]:
        return {"total": 0, "done": 0, "sum": 0.0, "n": 0, "drafts": 0}

    def add(acc: dict[str, Any], mo: dict[str, Any]) -> None:
        acc["total"] += 1
        if mo.get("state") == "draft":
            acc["drafts"] += 1
        if mo.get("state") == "done":
            acc["done"] += 1
        h = hours_between(mo.get("create_date"), mo.get("date_start"))
        if h:
            acc["sum"] += h
            acc["n"] += 1

    def finish(acc: dict[str, Any]) -> dict[str, Any]:
        return {"total_mo": acc["total"], "pct_completed_mo": _pct(acc["done"], acc["total"]),
                "avg_processing_time_hours": _avg(acc["sum"], acc["n"]), "mo_drafts": acc["drafts"]}

    people, overall = _by_employee(orders, lambda mo: _person(mo.get("user_id"), mo.get("create_uid")), blank, add)
    return [{"employee": a["employee"], **finish(a)} for a in people.values()], finish(overall)


# --- reading Odoo ----------------------------------------------------------------------------------------------------


async def _read(client: OdooClient, model: str, domain: list[Any], fields: list[str]) -> tuple[list[dict[str, Any]], bool]:
    """Every record of the domain (a total order for paging), up to MAX_ROWS; the flag says some were left out."""
    out: list[dict[str, Any]] = []
    offset = 0
    while True:
        rows = await client.call(model, "search_read", domain=domain, fields=fields, limit=PAGE, offset=offset,
                                 order="id") or []
        out.extend(rows)
        if len(rows) < PAGE:
            return out, False
        offset += PAGE
        if len(out) >= MAX_ROWS:
            return out, True


async def _subtypes(client: OdooClient, module: str, xmlid: str, model: str, names: list[str]) -> list[int]:
    """The id of the message subtype that Odoo logs when a record is confirmed or validated: by its external id when
    the API user may read those, else by name."""
    try:
        rows = await client.call("ir.model.data", "search_read",
                                 domain=[("module", "=", module), ("name", "=", xmlid)], fields=["res_id"], limit=1)
        if rows:
            return [int(rows[0]["res_id"])]
    except UpstreamError:
        pass
    try:
        rows = await client.call("mail.message.subtype", "search_read",
                                 domain=[("res_model", "=", model), ("name", "in", names)], fields=["id"])
        return [int(r["id"]) for r in rows or []]
    except UpstreamError:
        return []


async def _first_messages(client: OdooClient, model: str, ids: list[int], subtypes: list[int]) -> dict[int, str]:
    """Record id → the date of its first message of one of the subtypes."""
    out: dict[int, str] = {}
    if not ids or not subtypes:
        return out
    for i in range(0, len(ids), CHUNK):
        rows = await client.call("mail.message", "search_read",
                                 domain=[("model", "=", model), ("res_id", "in", ids[i:i + CHUNK]),
                                         ("subtype_id", "in", subtypes)],
                                 fields=["res_id", "date"], order="date asc, id asc", limit=CHUNK * 10)
        for r in rows or []:
            out.setdefault(int(r["res_id"]), r["date"])
    return out


async def _first_orders(client: OdooClient, partners: list[int], companies: list[int]) -> dict[int, str]:
    """Customer id → the date of their first order that is not cancelled, over every employee."""
    out: dict[int, str] = {}
    for i in range(0, len(partners), CHUNK):
        domain = [("partner_id", "in", partners[i:i + CHUNK]), ("state", "!=", "cancel"),
                  ("company_id", "in", companies)]
        try:
            rows = await client.call("sale.order", "formatted_read_group", domain=domain, groupby=["partner_id"],
                                     aggregates=["date_order:min"])
        except UpstreamError:
            rows = await client.call("sale.order", "read_group", domain=domain, fields=["date_order:min"],
                                     groupby=["partner_id"], lazy=False)
        for r in rows or []:
            p = r.get("partner_id")
            first = r.get("date_order:min", r.get("date_order"))
            if p and first:
                out[int(p[0] if isinstance(p, (list, tuple)) else p)] = str(first)
    return out


class EmployeeKpis:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # -- which Odoo companies the request is about ------------------------------------------------------------------
    async def _client(self, ws_id: str) -> tuple[OdooClient, list[dict[str, Any]], list[int]]:
        """The Odoo client of the workspace, the companies it can open and the ones the company filter chose."""
        ref: dict[str, Any] = {}
        try:
            ref = get_dataset(self.engine, ws_id, self.engine.analysis.ledger_id(ws_id))["source_ref"]
        except (Invalid, NotFound):
            ref = {}   # no ledger (or one that did not come from Odoo): every company the API user can open
        connection_id = ref.get("connection_id") if ref.get("provider") == "odoo" else None
        connection = get_connection(self.engine, ws_id, connection_id, "odoo")
        client = OdooClient(self.engine, connection)
        companies = (await client.company()).get("companies") or []
        if loads(connection["config"], {}).get("scope") == "one" and client.company_id:
            ids = [int(client.company_id)]
        elif ref.get("company_id") is not None and ref.get("provider") == "odoo":
            ids = company_tree(companies, int(ref["company_id"])) if ref.get("group") else [int(ref["company_id"])]
        else:
            ids = [c["id"] for c in companies]
        ids = [i for i in ids if any(c["id"] == i for c in companies)] or [c["id"] for c in companies]
        client.company_ids = ids
        return client, companies, ids

    # -- the page ---------------------------------------------------------------------------------------------------
    async def get(self, ws_id: str, area: str, d_from: str | None, d_to: str | None) -> dict[str, Any]:
        if area not in AREAS:
            raise NotFound("That KPI area does not exist.")
        today = date.today()
        end = date.fromisoformat(d_to) if d_to else today
        start = date.fromisoformat(d_from) if d_from else end - timedelta(days=DEFAULT_DAYS - 1)
        if end < start:
            raise Invalid("The span ends before it starts.")
        if (end - start).days > MAX_DAYS:
            raise Invalid("The span is too long.")
        f, t = start.isoformat(), end.isoformat()
        client, companies, ids = await self._client(ws_id)
        names = [c["name"] for c in companies if c["id"] in ids]
        out: dict[str, Any] = {"area": area, "from": f, "to": t, "companies": names, "weight": AREAS[area][0][0],
                               "metrics": [{"key": k, "kind": kind} for k, kind in AREAS[area]]}
        try:
            rows, overall, notes, truncated = await getattr(self, f"_{area}")(client, ids, f, t, (end - start).days + 1)
        except UpstreamError as exc:
            if exc.code in ("reconnect", "rate_limited"):
                raise
            # the Odoo user may not read this area, or its app is not installed
            return out | {"available": False, "reason": str(exc), "employees": [], "overall": None}
        rows.sort(key=lambda r: r[out["weight"]] or 0, reverse=True)
        return out | {"available": True, "employees": rows, "overall": overall, "notes": notes, "truncated": truncated}

    # -- the five areas ---------------------------------------------------------------------------------------------
    async def _sales(self, client: OdooClient, ids: list[int], f: str, t: str, days: int) -> tuple[Any, Any, list[str], bool]:
        orders, cut = await _read(client, "sale.order", _dt_span("date_order", f, t) + [
            ("company_id", "in", ids), ("state", "!=", "cancel")],
            ["user_id", "state", "create_date", "date_order", "invoice_status", "partner_id"])
        confirmed = [o for o in orders if o.get("state") in ("sale", "done")]
        subtypes = await _subtypes(client, "sale", "mt_order_confirmed", "sale.order", ["Sales Order Confirmed"])
        confirmed_at = await _first_messages(client, "sale.order", [o["id"] for o in confirmed], subtypes)
        notes: list[str] = []
        if not subtypes:
            notes.append("confirm_time_from_order_date")
        for o in confirmed:     # the order's own date is the fallback when Odoo's log cannot be read
            if o["id"] not in confirmed_at and o.get("date_order"):
                confirmed_at[o["id"]] = o["date_order"]
        partners = sorted({o["partner_id"][0] for o in confirmed if isinstance(o.get("partner_id"), (list, tuple))})
        first = await _first_orders(client, partners, ids)
        rows, overall = sales_figures(orders, confirmed_at, first, f, t)
        return rows, overall, notes, cut

    async def _purchase(self, client: OdooClient, ids: list[int], f: str, t: str, days: int) -> tuple[Any, Any, list[str], bool]:
        orders, cut = await _read(client, "purchase.order", _dt_span("date_order", f, t) + [
            ("company_id", "in", ids), ("state", "!=", "cancel")],
            ["user_id", "state", "create_date", "date_approve"])
        rows, overall = purchase_figures(orders)
        return rows, overall, [], cut

    async def _accounting(self, client: OdooClient, ids: list[int], f: str, t: str, days: int) -> tuple[Any, Any, list[str], bool]:
        moves, cut = await _read(client, "account.move", _day_span("date", f, t) + [
            ("company_id", "in", ids), ("move_type", "in", ["out_invoice", "out_refund", "in_invoice", "in_refund"]),
            ("state", "!=", "cancel")],
            ["invoice_user_id", "create_uid", "state", "create_date", "move_type"])
        posted = [m["id"] for m in moves if m.get("state") == "posted"]
        subtypes = await _subtypes(client, "account", "mt_invoice_validated", "account.move",
                                   ["Validated", "Invoice Validated"])
        validated_at = await _first_messages(client, "account.move", posted, subtypes)
        notes = [] if subtypes else ["validate_time_unknown"]
        rows, overall = accounting_figures(moves, validated_at)
        return rows, overall, notes, cut

    async def _inventory(self, client: OdooClient, ids: list[int], f: str, t: str, days: int) -> tuple[Any, Any, list[str], bool]:
        pickings, cut = await _read(client, "stock.picking", _dt_span("scheduled_date", f, t) + [
            ("company_id", "in", ids), ("state", "!=", "cancel")],
            ["user_id", "create_uid", "state", "scheduled_date", "date_deadline", "date_done", "create_date", "move_ids"])
        # what is still open from before the span is also waiting for someone
        late, cut_late = await _read(client, "stock.picking", [
            ("scheduled_date", "<", f"{f} 00:00:00"), ("company_id", "in", ids), ("state", "in", list(TO_PROCESS))],
            ["user_id", "create_uid", "state", "move_ids"])
        rows, overall = inventory_figures(pickings, days, late)
        return rows, overall, [], cut or cut_late

    async def _manufacturing(self, client: OdooClient, ids: list[int], f: str, t: str, days: int) -> tuple[Any, Any, list[str], bool]:
        orders, cut = await _read(client, "mrp.production", _dt_span("date_start", f, t) + [
            ("company_id", "in", ids), ("state", "!=", "cancel")],
            ["user_id", "create_uid", "state", "create_date", "date_start"])
        rows, overall = manufacturing_figures(orders)
        return rows, overall, [], cut
