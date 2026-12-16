"""Why one journal entry is flagged in the validation tab: the same rules as the validation checks, applied to the
lines of that entry. Each finding names its check (the page words it), its level, and the figures behind it."""

from __future__ import annotations

from typing import Any

from .roles import INCOME_ROLES, PL_ROLES, account_key
from .operations import SUSPENSE_WORDS


def entry_findings(lines: list[dict[str, Any]], *, led: Any, chosen: Any, month_key: str | None, today: str) -> list[dict[str, Any]]:
    """``lines``: the lines of one entry (as ``Ledger.lines`` holds them). ``chosen``: the accounts whose role is confirmed.
    ``month_key``: the month whose closing balances the suspense rule reads."""
    out: list[dict[str, Any]] = []

    def add(kind: str, level: str, **detail: Any) -> None:
        out.append({"kind": kind, "level": level, **detail})

    if not lines:
        return out
    debit = sum(ln["debit"] for ln in lines)
    credit = sum(ln["credit"] for ln in lines)
    if abs(debit - credit) > 0.01:
        add("unbalanced_entries", "high", debit=round(debit, 2), credit=round(credit, 2), difference=round(debit - credit, 2))
    if len(lines) == 1:
        add("single_line_entries", "medium")
    for ln in lines:
        row = ln.get("row")
        if not ln.get("account"):
            add("no_account", "high", row=row)
        if ln.get("date") and ln["date"] > today:
            add("future_date", "medium", row=row, date=ln["date"])
        if ln["debit"] > 0 and ln["credit"] > 0:
            add("debit_and_credit", "medium", row=row, debit=round(ln["debit"], 2), credit=round(ln["credit"], 2))
        if ln["debit"] == 0 and ln["credit"] == 0:
            add("zero_lines", "low", row=row, account=ln.get("account"))
        role = led.role_of(ln)
        if role in INCOME_ROLES and ln["debit"] > 0 and ln["credit"] == 0:
            add("contra_postings", "low", row=row, account=ln.get("account"), amount=round(ln["debit"], 2), side="debit")
        elif role in PL_ROLES and role not in INCOME_ROLES and ln["credit"] > 0 and ln["debit"] == 0:
            add("contra_postings", "low", row=row, account=ln.get("account"), amount=round(ln["credit"], 2), side="credit")
        key = account_key(ln["account_code"], ln["account"])
        if key not in chosen:
            add("unconfirmed_roles", "medium", account=ln.get("account"))
        if month_key is not None and any(w in (led.names.get(key, key) or "").lower() for w in SUSPENSE_WORDS):
            bal = (led.balances.get(key) or {}).get(month_key, 0.0)
            if abs(bal) > 0.005:
                add("suspense_balances", "high", account=ln.get("account"), balance=round(bal, 2))
    return out
