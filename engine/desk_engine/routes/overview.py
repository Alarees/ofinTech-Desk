"""Executive overview and its drill-down: figures → profit and loss → accounts → ledger lines → one entry.

Everything is read-only and needs the viewer role, like the datasets the figures come from. The reporting month
is a query parameter on every step so the path keeps its context."""

from __future__ import annotations

import asyncio
from typing import Any

from starlette.responses import Response

from ..errors import Invalid
from ..web import Ctx, Router

router = Router()
MONTH = r"^\d{4}-(0[1-9]|1[0-2])$"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _month(ctx: Ctx) -> str | None:
    import re

    m = ctx.request.query_params.get("month") or None
    if m is not None and not re.match(MONTH, m):
        raise Invalid("The month is written YYYY-MM.")
    return m


def _day(ctx: Ctx, name: str) -> str | None:
    import re

    d = ctx.request.query_params.get(name) or None
    if d is not None and not re.match(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$", d):
        raise Invalid(f"{name} is a date written YYYY-MM-DD.")
    return d


@router.get("/api/w/{ws}/overview", role="viewer")
async def overview(ctx: Ctx) -> dict[str, Any]:
    """``?month=`` the reporting month, ``?ledger=`` the company, and optionally ``?from=`` and/or ``?to=`` (days):
    the figures of that span in ``period`` (no ``from`` means from the start of the ledger)."""
    return await ctx.engine.overview.get(ctx.ws_id, ctx.workspace, _month(ctx), ctx.request.query_params.get("ledger") or None,
                                         _day(ctx, "from"), _day(ctx, "to"))


@router.get("/api/w/{ws}/review", role="viewer")
async def year_in_review(ctx: Ctx) -> dict[str, Any]:
    """The year as a handful of cards (``analysis/review.py``). ``?year=`` picks one; without it, the latest."""
    raw = ctx.request.query_params.get("year") or None
    if raw is not None and not (raw.isdigit() and len(raw) == 4):
        raise Invalid("The year is written YYYY.")
    return await asyncio.to_thread(ctx.engine.review.get, ctx.ws_id, ctx.workspace, int(raw) if raw else None)


@router.get("/api/w/{ws}/overview/profitability", role="viewer")
async def profitability(ctx: Ctx) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.engine.overview.profitability, ctx.ws_id, ctx.workspace, _month(ctx))


@router.get("/api/w/{ws}/overview/breakdown/{measure}", role="viewer")
async def breakdown(ctx: Ctx) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.engine.overview.breakdown, ctx.ws_id, ctx.workspace,
                                   ctx.request.path_params["measure"], _month(ctx))


@router.get("/api/w/{ws}/overview/transactions/{measure}", role="viewer")
async def transactions(ctx: Ctx) -> dict[str, Any]:
    key = ctx.request.query_params.get("account")
    if not key:
        raise Invalid("Which account? Pass its key as ?account=.")
    return await asyncio.to_thread(ctx.engine.overview.transactions, ctx.ws_id, ctx.workspace,
                                   ctx.request.path_params["measure"], key, _month(ctx))


@router.get("/api/w/{ws}/overview/entries/{entry:path}", role="viewer")
async def entry(ctx: Ctx) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.engine.overview.entry, ctx.ws_id, ctx.workspace,
                                   ctx.request.path_params["entry"], _month(ctx))


@router.post("/api/w/{ws}/overview/insights", role="viewer")
async def insights(ctx: Ctx) -> dict[str, Any]:
    lang = (ctx.request.query_params.get("lang") or "en")[:2]
    names = {"en": "English", "ar": "Arabic", "es": "Spanish", "fr": "French"}
    return await ctx.engine.overview.ai_insights(ctx.ws_id, ctx.workspace, _month(ctx), names.get(lang, "English"))


# ---- the CFO's pages ------------------------------------------------------------------------------------------------
@router.get("/api/w/{ws}/overview/statements", role="viewer")
async def statements(ctx: Ctx) -> dict[str, Any]:
    periods = ctx.request.query_params.get("periods") or "12"
    if not periods.isdigit() or not 1 <= int(periods) <= 36:
        raise Invalid("periods is a number from 1 to 36.")
    return await asyncio.to_thread(ctx.engine.statements.statements, ctx.ws_id, ctx.workspace, _month(ctx), int(periods))


@router.get("/api/w/{ws}/overview/budget", role="viewer")
async def budget(ctx: Ctx) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.engine.statements.budget, ctx.ws_id, ctx.workspace, _month(ctx))


@router.get("/api/w/{ws}/overview/parties/{kind}", role="viewer")
async def parties(ctx: Ctx) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.engine.statements.parties, ctx.ws_id, ctx.workspace, ctx.request.path_params["kind"], _month(ctx))


@router.get("/api/w/{ws}/overview/anomalies", role="viewer")
async def anomalies(ctx: Ctx) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.engine.statements.anomalies, ctx.ws_id, ctx.workspace, _month(ctx))


# ---- the accountant's and the accounting manager's pages -------------------------------------------------------------
@router.get("/api/w/{ws}/ledger/entries", role="viewer")
async def ledger_entries(ctx: Ctx) -> dict[str, Any]:
    q = ctx.request.query_params
    offset, limit = q.get("offset") or "0", q.get("limit") or "100"
    if not offset.isdigit() or not limit.isdigit() or not 1 <= int(limit) <= 500:
        raise Invalid("offset is a number and limit is 1 to 500.")
    min_amount = q.get("min")
    if min_amount is not None and min_amount != "":
        try:
            min_amount_f: float | None = float(min_amount)
        except ValueError as exc:
            raise Invalid("min is a number.") from exc
    else:
        min_amount_f = None
    return await asyncio.to_thread(ctx.engine.operations.entries, ctx.ws_id, ctx.workspace, month=_month(ctx), q=q.get("q"),
                                   account=q.get("account"), party=q.get("party"), kind=q.get("type"), min_amount=min_amount_f,
                                   unbalanced_only=q.get("unbalanced") == "1", offset=int(offset), limit=int(limit))


@router.get("/api/w/{ws}/ledger/accounts", role="viewer")
async def ledger_accounts(ctx: Ctx) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.engine.operations.accounts, ctx.ws_id, ctx.workspace, _month(ctx))


@router.get("/api/w/{ws}/ledger/validation", role="viewer")
async def ledger_validation(ctx: Ctx) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.engine.operations.validation, ctx.ws_id, ctx.workspace, _month(ctx))


def _labels(raw: str | None) -> dict[str, Any]:
    """The words the page shows, sent so the file reads in its language: an object of groups of strings."""
    import json

    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise Invalid("labels is a JSON object.") from None
    ok = isinstance(data, dict) and len(raw) <= 16_000 and all(
        isinstance(g, dict) and len(g) <= 80 and all(isinstance(v, str) and len(v) <= 200 for v in g.values()) for g in data.values())
    if not ok:
        raise Invalid("labels: groups of short strings.")
    return data


@router.get("/api/w/{ws}/ledger/validation/export", role="viewer")
async def ledger_validation_export(ctx: Ctx) -> Response:
    """Every item of the validation checks as Excel: ``?kind=`` one heading (one sheet), else all of them with a summary;
    ``?month=`` as on the page; ``?labels=`` the page's words (JSON); ``?rtl=1`` right-to-left sheets."""
    from ..analysis.validation_export import validation_xlsx

    q = ctx.request.query_params
    kind = q.get("kind") or None
    labels = _labels(q.get("labels"))
    month = _month(ctx)
    v = await asyncio.to_thread(ctx.engine.operations.validation, ctx.ws_id, ctx.workspace, month, True)
    if kind and all(c["kind"] != kind for c in v["checks"]):
        raise Invalid("That heading does not exist.")
    data = await asyncio.to_thread(validation_xlsx, v, labels, kind=kind, rtl=q.get("rtl") == "1")
    name = f"OfinTech-Desk-validation-{kind or 'all'}-{month or 'all-months'}.xlsx"
    return Response(data, media_type=XLSX, headers={"content-disposition": f'attachment; filename="{name}"'})


@router.get("/api/w/{ws}/oversight", role="admin")   # team activity comes from the audit log, which admins read
async def oversight(ctx: Ctx) -> dict[str, Any]:
    return await ctx.engine.operations.oversight(ctx.ws_id, ctx.workspace)
