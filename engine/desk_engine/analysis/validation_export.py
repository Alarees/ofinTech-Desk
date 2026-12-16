"""The validation checks as an Excel workbook: every item of every heading, not the eight samples the page shows.

One sheet per heading (the checks that found something), plus a summary sheet listing all headings with their counts
when the whole set is exported. The page sends the words it shows (headings, columns, roles) so the file reads in the
language of the screen; what it leaves out falls back to the plain keys. Values are cells, never formulas: a name that
starts with ``=`` stays text."""

from __future__ import annotations

import io
import re
from typing import Any

from ..close.pack import _styles, _table   # the same workbook look as the close pack

FIELDS = ("entry", "row", "date", "account", "role", "debit", "credit", "difference", "amount", "side", "balance")
NUMBERS = {"debit", "credit", "difference", "amount", "balance"}
MAX_ROWS = 100_000   # per sheet; a sheet that is cut says so on its last row
_BAD = re.compile(r"[\[\]:*?/\\]")


def _sheet_name(text: str, used: set[str]) -> str:
    base = (_BAD.sub(" ", text).strip() or "Sheet")[:31]
    name, n = base, 2
    while name.lower() in used:
        suffix = f" {n}"
        name, n = base[:31 - len(suffix)] + suffix, n + 1
    used.add(name.lower())
    return name


def _words(labels: dict[str, Any], group: str) -> dict[str, str]:
    g = labels.get(group)
    return {str(k): str(v) for k, v in g.items()} if isinstance(g, dict) else {}


def validation_xlsx(v: dict[str, Any], labels: dict[str, Any] | None = None, *, kind: str | None = None, rtl: bool = False) -> bytes:
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    labels = labels or {}
    kinds, cols, roles, ui = (_words(labels, k) for k in ("kinds", "cols", "roles", "ui"))
    levels, sides = _words(labels, "levels"), _words(labels, "sides")
    st = _styles()
    wb = Workbook()
    used: set[str] = set()
    checks = [c for c in v["checks"] if (c["kind"] == kind if kind else True)]

    def sheet(ws: Any) -> Any:
        ws.sheet_view.rightToLeft = rtl
        return ws

    if not kind:
        ws = sheet(wb.active)
        ws.title = _sheet_name(ui.get("summary", "Summary"), used)
        ws.cell(row=1, column=1, value=ui.get("title", "Validation")).font = st["title"]
        month = v.get("month") or ui.get("all_months", "All months")
        ws.cell(row=2, column=1, value=f"{ui.get('month', 'Month')}: {month}").font = st["muted"]
        _table(ws, [ui.get("heading", "Heading"), ui.get("level", "Level"), ui.get("count", "Count")],
               [[kinds.get(c["kind"], c["kind"]), levels.get(c["level"], c["level"]), c["count"]] for c in checks],
               [52, 30, 12], st, start=4)
        ws.freeze_panes = None
    else:
        wb.remove(wb.active)

    for c in checks:
        if not c["samples"]:
            continue
        present = [f for f in FIELDS if any(f in s for s in c["samples"])]
        ws = sheet(wb.create_sheet(_sheet_name(kinds.get(c["kind"], c["kind"]), used)))
        rows = []
        for s in c["samples"][:MAX_ROWS]:
            row: list[Any] = []
            for f in present:
                x = s.get(f)
                if f == "role" and x:
                    x = roles.get(str(x), x)
                elif f == "side" and x:
                    x = sides.get(str(x), x)
                elif f in NUMBERS and x is not None:
                    x = float(x)
                row.append(x)
            rows.append(row)
        _table(ws, [cols.get(f, f) for f in present], rows,
               [30 if f in ("entry", "account") else 16 for f in present], st)
        if len(c["samples"]) > MAX_ROWS:
            ws.cell(row=len(rows) + 3, column=1, value=ui.get("truncated", f"Only the first {MAX_ROWS} rows are shown.")).font = st["muted"]
        for i, _ in enumerate(present, 1):
            ws.column_dimensions[get_column_letter(i)].bestFit = True
    if not wb.sheetnames:   # nothing to list: an empty workbook cannot be saved
        ws = sheet(wb.create_sheet(_sheet_name(ui.get("summary", "Summary"), used)))
        ws.cell(row=1, column=1, value=ui.get("nothing", "Nothing to export."))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
