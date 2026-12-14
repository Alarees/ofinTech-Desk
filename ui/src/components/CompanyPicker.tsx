// The company filter. A connected Odoo with several companies (and every imported ledger file) is a general ledger
// of its own; the choice made here is sent with every report read (lib/ledger.ts) and the page is built again from
// that ledger. Hidden while the workspace has a single ledger.
import { Fragment, useEffect, useState, type ReactNode } from "react";
import { get } from "../lib/api";
import { wsPath, type Workspace } from "../lib/app";
import { tr } from "../lib/i18n";
import { activeLedger, onLedgerChange, setActiveLedger } from "../lib/ledger";

type Ledger = { id: string; name: string; path?: string[]; group?: boolean };
type Ledgers = { ledgers: Ledger[]; default: string | null };

/** The companies in Odoo's tree, top company first, each followed by its own group (with its branches) and then its
 *  branches, so the picker reads as the structure of the group. */
export function orderLedgers(ls: Ledger[]): Ledger[] {
  const cmp = (a: string[], b: string[]): number => {
    for (let i = 0; i < Math.min(a.length, b.length); i++) {
      if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
    }
    return a.length - b.length;
  };
  return [...ls].sort((x, y) => cmp(x.path || [], y.path || []) || Number(!!x.group) - Number(!!y.group)
    || x.name.localeCompare(y.name));
}

/** The text shown in the picker: the company's name indented by its depth in the tree. */
export function ledgerOption(l: Ledger): string {
  const depth = Math.max(0, (l.path || []).length - 1);
  const base = l.group ? `${(l.path || []).slice(-1)[0] ?? ledgerLabel(l.name)} (${tr("with branches")})` : ledgerLabel(l.name);
  return depth ? `${"\u00A0\u00A0\u00A0\u00A0".repeat(depth)}└ ${base}` : base;
}

/** "Odoo: Acme Inc · General ledger" is shown as "Odoo: Acme Inc". */
export function ledgerLabel(name: string): string {
  return name.replace(/ · General ledger$/, "");
}

export function CompanyPicker({ ws }: { ws: Workspace }): ReactNode {
  const [data, setData] = useState<Ledgers | null>(null);
  const [, bump] = useState(0);
  useEffect(() => onLedgerChange(() => bump((n) => n + 1)), []);
  useEffect(() => {
    let live = true;
    const load = () => {
      get<Ledgers>(wsPath(ws, "/ledgers")).then((d) => { if (live) setData(d); }).catch(() => { if (live) setData(null); });
    };
    load();
    window.addEventListener("hashchange", load);   // a sync may have added companies since the last page
    return () => { live = false; window.removeEventListener("hashchange", load); };
  }, [ws.id]);
  const ledgers = orderLedgers(data?.ledgers || []);
  const chosen = activeLedger(ws.id);
  const known = chosen && ledgers.some((l) => l.id === chosen) ? chosen : null;
  useEffect(() => {
    // nothing chosen yet: start from the ledger that adds the companies up, when there is one
    if (known || ledgers.length < 2) return;
    const all = ledgers.find((l) => /· All companies/.test(l.name) || /^Odoo: All companies/.test(l.name));
    if (all) setActiveLedger(ws.id, all.id);
  }, [known, ledgers.map((l) => l.id).join(","), ws.id]);
  if (ledgers.length < 2) return null;
  const value = known || data?.default || ledgers[0].id;
  return (
    <div className="ws-switch">
      <label className="sr" htmlFor="company-select">{tr("Company")}</label>
      <select id="company-select" value={value} onChange={(e) => setActiveLedger(ws.id, e.target.value)}>
        {ledgers.map((l) => <option key={l.id} value={l.id}>{ledgerOption(l)}</option>)}
      </select>
    </div>
  );
}

/** Builds the page below again when the company changes, so every report reads the ledger that was chosen. */
export function LedgerBoundary({ ws, children }: { ws: Workspace; children: ReactNode }): ReactNode {
  const [n, bump] = useState(0);
  useEffect(() => onLedgerChange(() => bump((x) => x + 1)), []);
  return <Fragment key={`${ws.id}:${activeLedger(ws.id) || ""}:${n}`}>{children}</Fragment>;
}
