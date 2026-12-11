// The company filter. A connected Odoo with several companies (and every imported ledger file) is a general ledger
// of its own; the choice made here is sent with every report read (lib/ledger.ts) and the page is built again from
// that ledger. Hidden while the workspace has a single ledger.
import { Fragment, useEffect, useState, type ReactNode } from "react";
import { get } from "../lib/api";
import { wsPath, type Workspace } from "../lib/app";
import { tr } from "../lib/i18n";
import { activeLedger, onLedgerChange, setActiveLedger } from "../lib/ledger";

type Ledgers = { ledgers: { id: string; name: string }[]; default: string | null };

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
  const ledgers = data?.ledgers || [];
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
        {ledgers.map((l) => <option key={l.id} value={l.id}>{ledgerLabel(l.name)}</option>)}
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
