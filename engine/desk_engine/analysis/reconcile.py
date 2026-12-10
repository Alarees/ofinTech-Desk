"""Bank reconciliation: one month of a bank statement against the ledger's bank and cash lines.

What it does is what a person does with two printouts and a pen: ticks off every movement that appears on both,
and lists what is left on each side. A movement is ticked when the direction and the amount agree to the cent, on
the same date first, then within a few days, then on the amount alone within the month (and those last ones are
listed, because they are the ones worth a second look). It reads; it posts nothing, proposes no entry, carries no
score and learns nothing from what the accountant then decides.

Why it exists. On 23 and 24 Nov 2026 two models were asked to compare a statement's closing balance with the books.
With only a dataset query to work with, one took the highest balance on the statement for the closing balance,
and one ran sixteen queries and stopped without an answer. The question is closed (the two files hold the whole
answer), so it is answered here, in code, and the model reports it.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from ..errors import Invalid

WINDOW_DAYS = 3
MAX_ROWS = 50_000
MAX_GROUP_SIZE = 8
MAX_CANDIDATES = 24
MAX_WORK_PER_MOVEMENT = 2_000
MAX_TOTAL_WORK = 2_000_000
MAX_PARTIES_PER_MOVEMENT = 12

# Column names as banks and spreadsheets write them (English, Arabic, Spanish, French). On a bank statement a
# credit is money received and a debit is money paid: the bank's side of the account, the reverse of the ledger's.
NAMES: dict[str, tuple[str, ...]] = {
    "date": ("date", "transaction date", "value date", "posting date", "التاريخ", "تاريخ", "تاريخ العملية", "fecha",
             "fecha valor", "date d'opération", "date de valeur"),
    "money_in": ("money in", "paid in", "in", "credit", "credits", "deposit", "deposits", "receipts", "received",
                 "دائن", "إيداع", "ايداع", "إيداعات", "وارد", "الوارد", "مقبوضات", "entrada", "entradas", "abono",
                 "abonos", "haber", "ingresos", "crédit", "crédits", "encaissement", "encaissements"),
    "money_out": ("money out", "paid out", "out", "debit", "debits", "withdrawal", "withdrawals", "payments", "paid",
                  "مدين", "سحب", "سحوبات", "صادر", "الصادر", "مدفوعات", "salida", "salidas", "cargo", "cargos", "debe",
                  "pagos", "débit", "débits", "décaissement", "décaissements"),
    "amount": ("amount", "المبلغ", "مبلغ", "importe", "monto", "montant"),
    "balance": ("balance", "running balance", "closing balance", "الرصيد", "رصيد", "saldo", "solde"),
    "description": ("description", "details", "narrative", "particulars", "memo", "reference", "transaction",
                    "البيان", "الوصف", "التفاصيل", "الشرح", "concepto", "descripción", "descripcion", "detalle",
                    "libellé", "libelle", "désignation"),
}
_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y", "%d %b %Y", "%d %B %Y")


def _norm(name: Any) -> str:
    return " ".join(str(name or "").replace("_", " ").strip().lower().split())


def detect_columns(columns: list[dict[str, Any]], given: dict[str, Any] | None = None) -> dict[str, int]:
    """Which column of the statement is the date, the money in and out (or one signed amount), the balance and the
    description: the names a caller gave, else the usual names. Raises Invalid, naming the columns it found, when
    it cannot tell where the date or the amounts are."""
    names = [_norm(c.get("name")) for c in columns]
    found: dict[str, int] = {}
    for role, asked in (given or {}).items():
        if role not in NAMES or not asked:
            continue
        if _norm(asked) not in names:
            raise Invalid(f"The statement has no column “{asked}”. Its columns are: "
                          + ", ".join(str(c.get("name")) for c in columns) + ".", code="no_such_column")
        found[role] = names.index(_norm(asked))
    for role, usual in NAMES.items():
        if role in found:
            continue
        hit = next((i for i, n in enumerate(names) if n in usual and i not in found.values()), None)
        if hit is None and role == "date":
            hit = next((i for i, c in enumerate(columns) if c.get("type") == "date"), None)
        if hit is not None:
            found[role] = hit
    if "description" not in found:
        text = next((i for i, c in enumerate(columns) if c.get("type") == "text" and i not in found.values()), None)
        if text is not None:
            found["description"] = text
    if "date" not in found or not ({"money_in", "money_out"} & set(found) or "amount" in found):
        raise Invalid("This does not read as a bank statement: it needs a date column and either money in and money "
                      "out columns or one amount column. Its columns are: "
                      + ", ".join(str(c.get("name")) for c in columns)
                      + ". Name them with columns (date, money_in, money_out, amount, balance, description).",
                      code="not_a_statement")
    return found


def _day(v: Any) -> str | None:
    text = str(v or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", text):
        return text[:10]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    text = str(v).strip().replace(",", "").replace(" ", "").replace(" ", "")
    neg = text.startswith("(") and text.endswith(")")
    try:
        n = float(text.strip("()"))
    except ValueError:
        return None
    return -n if neg else n


def statement_lines(rows: list[list[Any]], cols: dict[str, int]) -> tuple[list[dict[str, Any]], int]:
    """The statement's rows as movements and balances, and how many rows had no readable date."""
    out: list[dict[str, Any]] = []
    unread = 0
    for n, row in enumerate(rows, start=1):
        day = _day(row[cols["date"]])
        if day is None:
            unread += 1
            continue
        money_in = money_out = 0.0
        if "amount" in cols and not ({"money_in", "money_out"} & set(cols)):
            amount = _num(row[cols["amount"]]) or 0.0
            money_in, money_out = (amount, 0.0) if amount >= 0 else (0.0, -amount)
        else:
            money_in = abs(_num(row[cols["money_in"]]) or 0.0) if "money_in" in cols else 0.0
            money_out = abs(_num(row[cols["money_out"]]) or 0.0) if "money_out" in cols else 0.0
        out.append({"row": n, "date": day, "in": round(money_in, 2), "out": round(money_out, 2),
                    "balance": _num(row[cols["balance"]]) if "balance" in cols else None,
                    "text": str(row[cols["description"]] or "").strip() if "description" in cols else ""})
    return out, unread


def _gap(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def _cents(v: float) -> int:
    return round(v * 100)


def reconcile(statement: list[dict[str, Any]], book: list[dict[str, Any]], *, statement_opening: float | None,
              statement_closing: float | None, book_opening: float | None, book_closing: float | None,
              window: int = WINDOW_DAYS) -> dict[str, Any]:
    """Ticks off the movements both sides have and returns what is left, with the arithmetic of the difference.

    Each movement has ``date``, ``in`` and ``out`` (one of them zero) and whatever identifies it. Signs follow the
    account holder: ``in`` raises the balance on both sides."""
    def moves(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [dict(x, _dir="in" if x["in"] else "out", _c=_cents(x["in"] or x["out"]),
                     _party=_party(x), _used=False)
                for x in items if _cents(x["in"]) or _cents(x["out"])]
    s_moves, b_moves = moves(statement), moves(book)
    open_book: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for b in b_moves:
        open_book[(b["_dir"], b["_c"])].append(b)
    matched: list[dict[str, Any]] = []
    left = list(s_moves)
    for how, limit in (("same date", 0), (f"within {window} days", window), ("amount only", None)):
        still = []
        for s in left:
            pool = open_book.get((s["_dir"], s["_c"])) or []
            near = [b for b in pool if limit is None or _gap(s["date"], b["date"]) <= limit]
            if not near:
                still.append(s)
                continue
            b = min(near, key=lambda x: _gap(s["date"], x["date"]))
            pool.remove(b)
            matched.append({"statement": s, "book": b, "how": how, "days": _gap(s["date"], b["date"])})
        left = still
    def clean(x: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in x.items() if not k.startswith("_")}
    grouped_matches, ambiguous_groups, cut_short = _run_grouped_passes(left, open_book, window, clean)
    book_only = sorted((b for pool in open_book.values() for b in pool), key=lambda x: (x["date"], str(x.get("entry"))))
    bank_only = left

    def total(items: list[dict[str, Any]], key: str) -> float:
        return round(sum(x[key] for x in items), 2)
    # statement less ledger: a payment the bank has not seen leaves the statement higher, a deposit it has not seen
    # leaves it lower; a receipt only the bank has makes it higher, a charge only the bank has makes it lower
    explained = round(total(book_only, "out") - total(book_only, "in") + total(bank_only, "in") - total(bank_only, "out"), 2)
    difference = (None if statement_closing is None or book_closing is None
                  else round(statement_closing - book_closing, 2))
    opening_gap = (None if statement_opening is None or book_opening is None
                   else round(statement_opening - book_opening, 2))
    unexplained = None if difference is None else round(difference - explained - (opening_gap or 0.0), 2)

    by_how: dict[str, int] = defaultdict(int)
    for m in matched:
        by_how[m["how"]] += 1
    return {"statement_opening": statement_opening, "statement_closing": statement_closing,
            "book_opening": book_opening, "book_closing": book_closing, "difference": difference,
            "opening_difference": opening_gap, "explained": explained, "unexplained": unexplained,
            "statement_movements": len(s_moves), "book_movements": len(b_moves), "matched": len(matched),
            "matched_by": dict(by_how), "window_days": window,
            "grouped_matches": grouped_matches,
            "ambiguous_groups": ambiguous_groups,
            "grouped_search_cut_short": cut_short,
            "amount_only": [{"statement": clean(m["statement"]), "book": clean(m["book"]), "days": m["days"]}
                            for m in matched if m["how"] == "amount only"],
            "book_only": [clean(b) for b in book_only], "bank_only": [clean(s) for s in bank_only]}


def statement_balances(lines: list[dict[str, Any]], month: str) -> tuple[float | None, float | None, str | None]:
    """The statement's balance before the month's first movement and after its last, and the date of the last
    row: read from the balance column, in the order of the rows (the highest balance is not the closing one)."""
    rows = [x for x in lines if x["date"][:7] == month and x["balance"] is not None]
    if not rows:
        return None, None, None
    # a statement printed newest first: within one day its rows run backwards too
    newest_first = lines[0]["date"] > lines[-1]["date"]
    rows.sort(key=lambda x: (x["date"], -x["row"] if newest_first else x["row"]))
    first, last = rows[0], rows[-1]
    return round(first["balance"] - first["in"] + first["out"], 2), round(last["balance"], 2), last["date"]


def _party(item: dict[str, Any]) -> str:
    if item.get("party"):
        return str(item["party"]).strip().lower()
    text = str(item.get("text") or "").strip()
    if " · " in text:
        return text.rsplit(" · ", 1)[-1].strip().lower()
    return ""


def _party_ok(target_is_bank: bool, target: dict[str, Any], cand: dict[str, Any],
              has_party: bool | None, group_party: str) -> tuple[bool, bool, str]:
    c_party, t_party = cand["_party"], target["_party"]
    if target_is_bank:
        if has_party is None:
            next_has, next_party = bool(c_party), c_party
        else:
            if bool(c_party) != has_party or (has_party and c_party != group_party):
                return False, has_party, group_party
            next_has, next_party = has_party, group_party
        if next_party and t_party and next_party != t_party:
            return False, next_has, next_party
        return True, next_has, next_party
    if t_party and c_party and c_party != t_party:
        return False, True, t_party
    return True, bool(t_party), t_party


def _explain_group(single: dict[str, Any], group: list[dict[str, Any]], *, kind: str) -> tuple[str, int]:
    days = max((_gap(single["date"], item["date"]) for item in group), default=0)
    party = ""
    for item in [single, *group]:
        if item.get("party"):
            party = str(item["party"]).strip()
            break
        txt = str(item.get("text") or "").strip()
        if " · " in txt:
            party = txt.rsplit(" · ", 1)[-1].strip()
            break
    direction = "receipt" if single.get("_dir") == "in" else "payment"
    base = (f"one bank {direction} matched to {len(group)} ledger lines"
            if kind == "one_bank_to_many_book"
            else f"one ledger {direction} matched to {len(group)} bank lines")
    return (f"{base} for {party}" if party else base), days


def _find_subset_groups(target: dict[str, Any], candidates: list[dict[str, Any]], *, target_is_bank: bool,
                        budget: list[int], max_group_size: int = MAX_GROUP_SIZE,
                        max_work: int = MAX_WORK_PER_MOVEMENT) -> tuple[list[list[dict[str, Any]]], bool]:
    n = len(candidates)
    if n < 2:
        return [], False
    if budget[0] <= 0:
        return [], True
    suffix = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        suffix[i] = suffix[i + 1] + candidates[i]["_c"]
    target_c = target["_c"]
    solutions: list[list[dict[str, Any]]] = []
    seen_keys: set[tuple[int, ...]] = set()
    work, hit_limit = 0, False

    def dfs(idx: int, current_sum: int, path: list[dict[str, Any]], indices: list[int],
            has_party: bool | None, group_party: str) -> None:
        nonlocal work, hit_limit
        if len(solutions) >= 2 or hit_limit:
            return
        work += 1
        budget[0] -= 1
        if work > max_work or budget[0] < 0:
            hit_limit = True
            return
        if current_sum == target_c and len(path) >= 2:
            key = tuple(indices)
            if key not in seen_keys:
                seen_keys.add(key)
                solutions.append(list(path))
            return
        if idx >= n or len(path) >= max_group_size or current_sum >= target_c or current_sum + suffix[idx] < target_c:
            return
        for i in range(idx, n):
            if len(solutions) >= 2 or hit_limit:
                return
            cand = candidates[i]
            if current_sum + cand["_c"] > target_c:
                continue
            ok, next_has, next_party = _party_ok(target_is_bank, target, cand, has_party, group_party)
            if ok:
                path.append(cand)
                indices.append(i)
                dfs(i + 1, current_sum + cand["_c"], path, indices, next_has, next_party)
                indices.pop()
                path.pop()

    dfs(0, 0, [], [], None, "")
    return solutions, hit_limit


def _candidate_blocks(target: dict[str, Any], by_day_party: Any, days: tuple[str, ...], *,
                      max_parties: int = MAX_PARTIES_PER_MOVEMENT,
                      max_block: int = MAX_CANDIDATES) -> tuple[list[list[dict[str, Any]]], bool]:
    """The lines a movement could be a group of, in one block per party, and whether anything was left out.

    A group is all of one party or all of none (``_party_ok``), so searching party by party is the same search as
    over one long list, and a cap then leaves out lines of one party instead of hiding a whole party behind the
    lines of others. A movement that names its party reads two blocks, its own and the party-less one; a movement
    that names none reads the parties of its days until the cap, and says so.

    Each day's lines are held in order of amount, so the lines below the movement are found without reading the
    day, and the largest of them are taken first: a group of few large lines is what a batch or a payment run
    looks like. A block whose lines do not reach the movement is dropped, because no subset of it can: that is a
    proof, not a guess, and it is not counted as left out."""
    t_party, t_c = target["_party"], target["_c"]
    blocks: dict[str, list[dict[str, Any]]] = {}
    left_out = False
    for day in days:
        day_parties = by_day_party.get((target["_dir"], day))
        if not day_parties:
            continue
        for name in ((t_party, "") if t_party else day_parties):   # lazy: the cap below ends the scan
            pair = day_parties.get(name)
            if pair is None:
                continue
            items, cents = pair
            stop = bisect_left(cents, t_c)        # the lines strictly below the movement, largest last
            if not stop:
                continue
            block = blocks.get(name)
            if block is None:
                if len(blocks) >= max_parties:
                    left_out = True
                    break
                block = blocks[name] = []
            for i in range(stop - 1, -1, -1):
                if items[i]["_used"]:
                    continue
                if len(block) >= max_block:
                    left_out = True
                    break
                block.append(items[i])
        if left_out and len(blocks) >= max_parties:
            break
    out = [b for b in blocks.values() if len(b) >= 2 and sum(x["_c"] for x in b) >= t_c]
    return out, left_out


def _grouped_pass(targets: list[dict[str, Any]], by_day_party: dict[tuple[str, str], dict[str, list[dict[str, Any]]]],
                  days_of: Any, *, target_is_bank: bool, budget: list[int], clean: Any,
                  take: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """One grouped pass over ``targets``. ``take`` marks a matched group as used on both sides.

    A group is reported only when the search finished: one combination, the work limit untouched, and nothing left
    out of the candidates. A single combination found over a capped list is not proof that it is the only one, so
    it is left unmatched and counted as cut short, which is what the count in the result means."""
    grouped: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    kind = "one_bank_to_many_book" if target_is_bank else "one_book_to_many_bank"
    cut_short = 0
    for t in targets:
        if t["_used"]:
            continue
        if budget[0] <= 0:
            cut_short += 1          # the work ran out before this movement was looked at
            continue
        blocks, left_out = _candidate_blocks(t, by_day_party, days_of(t["date"]))
        if not blocks:
            if left_out:
                cut_short += 1
            continue
        sols: list[list[dict[str, Any]]] = []
        hit_limit = False
        for block in blocks:
            got, cut = _find_subset_groups(t, block, target_is_bank=target_is_bank, budget=budget)
            hit_limit = hit_limit or cut
            sols.extend(got)
            if len(sols) >= 2:
                break
        if len(sols) == 1 and not hit_limit and not left_out:
            chosen = sorted(sols[0], key=lambda x: (x["date"], str(x.get("entry") or ""), x.get("row", 0)))
            take(t, chosen)
            why, days = _explain_group(t, chosen, kind=kind)
            group = [clean(x) for x in chosen]
            one, many = (clean(t), group) if target_is_bank else (group, clean(t))
            grouped.append({"kind": kind, "statement": one, "book": many, "days": days, "why": why})
            continue
        if len(sols) >= 2:
            side = "book" if target_is_bank else "bank"
            ambiguous.append({"kind": kind, **({"statement": clean(t)} if target_is_bank else {"book": clean(t)}),
                              "candidates": [[clean(x) for x in grp] for grp in sols],
                              "why": f"multiple matching {side} combinations within date window"})
        elif hit_limit or left_out:
            cut_short += 1
    return grouped, ambiguous, cut_short


def _run_grouped_passes(left: list[dict[str, Any]], open_book: dict[tuple[str, int], list[dict[str, Any]]],
                        window: int, clean: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    budget = [MAX_TOTAL_WORK]
    day_cache: dict[str, tuple[str, ...]] = {}

    def near_days(day_str: str) -> tuple[str, ...]:
        res = day_cache.get(day_str)
        if res is None:
            base = date.fromisoformat(day_str)
            res = tuple((base + timedelta(days=o)).isoformat() for o in range(-window, window + 1))
            day_cache[day_str] = res
        return res

    def index(items: Any) -> dict[tuple[str, str], dict[str, tuple[list[dict[str, Any]], list[int]]]]:
        """The movements by direction and day, then by party, each day's lines in order of amount."""
        buckets: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
        for x in items:
            buckets[(x["_dir"], x["date"])][x["_party"]].append(x)
        out: dict[tuple[str, str], dict[str, tuple[list[dict[str, Any]], list[int]]]] = {}
        for key, parties in buckets.items():
            day: dict[str, tuple[list[dict[str, Any]], list[int]]] = {}
            for name, lst in parties.items():
                lst.sort(key=lambda x: (x["_c"], x["date"], str(x.get("entry") or ""), x.get("row", 0)))
                day[name] = (lst, [x["_c"] for x in lst])
            out[key] = day
        return out

    def take_book(s: dict[str, Any], chosen: list[dict[str, Any]]) -> None:
        s["_used"] = True
        for b in chosen:
            b["_used"] = True
            open_book[(b["_dir"], b["_c"])].remove(b)

    def take_bank(b: dict[str, Any], chosen: list[dict[str, Any]]) -> None:
        b["_used"] = True
        open_book[(b["_dir"], b["_c"])].remove(b)
        for s in chosen:
            s["_used"] = True

    book_lines = [b for pool in open_book.values() for b in pool]
    grouped, ambiguous, cut_short = _grouped_pass(
        sorted(left, key=lambda x: (x["date"], x.get("row", 0), x["_c"])), index(book_lines), near_days,
        target_is_bank=True, budget=budget, clean=clean, take=take_book)
    left[:] = [s for s in left if not s["_used"]]
    more = sorted((b for b in book_lines if not b["_used"]),
                  key=lambda x: (x["date"], str(x.get("entry") or ""), x["_c"]))
    g2, a2, c2 = _grouped_pass(more, index(left), near_days, target_is_bank=False, budget=budget,
                               clean=clean, take=take_bank)
    left[:] = [s for s in left if not s["_used"]]
    return grouped + g2, ambiguous + a2, cut_short + c2
