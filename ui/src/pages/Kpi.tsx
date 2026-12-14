// KPI: how each employee performs in sales, purchasing, accounting, inventory and manufacturing, read live from the
// connected Odoo over a span of days. Counts and durations only; the company filter of the app chooses the
// companies. Read-only: nothing here changes Odoo.
import { type ReactNode } from "react";
import { get } from "../lib/api";
import { useApp, wsPath } from "../lib/app";
import { fmtNumber } from "../lib/format";
import { Chart } from "../components/charts";
import { Empty, ErrorBox, Loading, PageHead, go, query, useLoad } from "../components/ui";
import { N, tr } from "../lib/i18n";

const AREAS: [string, string][] = [["sales", N("Sales")], ["purchase", N("Purchasing")], ["accounting", N("Accounting")],
  ["inventory", N("Inventory")], ["manufacturing", N("Manufacturing")]];
const METRIC: Record<string, string> = {
  quotations_count: N("Quotations and orders"), avg_response_time_hours: N("Avg. time to confirm"), new_customers: N("New customers"),
  pct_sales_without_invoice: N("Share of confirmed sales not invoiced"), sales_drafts: N("Drafts"),
  po_count: N("Purchase orders"), avg_lead_time_hours: N("Avg. time to approve"), purchase_drafts: N("Drafts"),
  total_invoices: N("Invoices and bills"), vendor_bills: N("Of which vendor bills"), pct_unposted_invoices: N("Draft share"), avg_confirm_time_hours: N("Avg. time to validate an invoice"), accounting_drafts: N("Drafts"),
  total_pickings: N("Transfers"), pickings_to_process: N("Transfers to process"), pct_on_time_fulfillment: N("On-time completion rate"), moves_per_day: N("Stock moves per day"),
  avg_validation_time_hours: N("Avg. time to validate a transfer"), inventory_drafts: N("Drafts"),
  total_mo: N("Manufacturing orders"), pct_completed_mo: N("Completion rate"), avg_processing_time_hours: N("Avg. time to start"), mo_drafts: N("Drafts"),
};
const NOTE: Record<string, string> = {
  confirm_time_from_order_date: N("The confirmation date could not be read from Odoo, so the time to confirm is counted to the order date."),
  validate_time_unknown: N("The validation date could not be read from Odoo, so the time to validate an invoice is not shown."),
};

const pad = (n: number): string => String(n).padStart(2, "0");
const ymd = (d: Date): string => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
function preset(id: string): [string, string] {
  const t = new Date();
  const today = new Date(t.getFullYear(), t.getMonth(), t.getDate());
  switch (id) {
    case "this_month": return [ymd(new Date(today.getFullYear(), today.getMonth(), 1)), ymd(today)];
    case "last_month": return [ymd(new Date(today.getFullYear(), today.getMonth() - 1, 1)), ymd(new Date(today.getFullYear(), today.getMonth(), 0))];
    case "this_year": return [ymd(new Date(today.getFullYear(), 0, 1)), ymd(today)];
    default: return [ymd(new Date(today.getFullYear(), today.getMonth(), today.getDate() - 29)), ymd(today)];
  }
}
const PRESETS: [string, string][] = [["last_30", N("Last 30 days")], ["this_month", N("This month")], ["last_month", N("Last month")],
  ["this_year", N("This year")]];

function show(v: number | null | undefined, kind: string): string {
  if (v === null || v === undefined) return "—";
  if (kind === "percent") return `${fmtNumber(v, 1)}%`;
  if (kind === "hours") return tr("{0} h", { 0: fmtNumber(v, 1) });
  return fmtNumber(v, Number.isInteger(v) ? 0 : 2);
}

function Controls({ area, from, to }: { area: string; from: string; to: string }): ReactNode {
  const open = (f: string, t: string) => go(`kpi/${area}?from=${f}&to=${t}`);
  return (
    <div className="row" style={{ flexWrap: "wrap", gap: 12, alignItems: "end", marginBottom: 16 }}>
      <label className="row xs" style={{ gap: 6 }}>{tr("From")}
        <input type="date" className="input" style={{ width: 160 }} value={from} max={to}
          onChange={(e) => e.target.value && open(e.target.value, to < e.target.value ? e.target.value : to)} /></label>
      <label className="row xs" style={{ gap: 6 }}>{tr("To")}
        <input type="date" className="input" style={{ width: 160 }} value={to} min={from}
          onChange={(e) => e.target.value && open(from > e.target.value ? e.target.value : from, e.target.value)} /></label>
      <div className="seg" role="group" aria-label={tr("Span")}>
        {PRESETS.map(([id, label]) => <button key={id} onClick={() => { const [f, t] = preset(id); open(f, t); }}>{tr(label)}</button>)}
      </div>
    </div>
  );
}

export function KpiPage({ tab }: { tab?: string }): ReactNode {
  const { ws } = useApp();
  const area = AREAS.some(([k]) => k === tab) ? (tab as string) : "sales";
  const q = query();
  const [d0, d1] = preset("last_30");
  const from = q.get("from") || d0;
  const to = q.get("to") || d1;
  const { data, error, loading } = useLoad<any>(
    () => get(wsPath(ws, `/analysis/employee-kpis/${area}?from=${from}&to=${to}`)), [ws.id, area, from, to]);

  const metrics: { key: string; kind: string }[] = data?.metrics || [];
  const head = (
    <>
      <PageHead title={tr("KPI")} sub={tr("How each employee performs, read live from Odoo. Counts and times only; the company filter chooses the companies.")} />
      <div className="seg" role="tablist" style={{ marginBottom: 16 }}>
        {AREAS.map(([k, label]) => <button key={k} role="tab" aria-pressed={k === area} aria-selected={k === area}
          onClick={() => go(`kpi/${k}?from=${from}&to=${to}`)}>{tr(label)}</button>)}
      </div>
      <Controls area={area} from={from} to={to} />
    </>
  );

  if (loading && !data) return <div className="page">{head}<Loading /></div>;
  if (error) return <div className="page">{head}<ErrorBox error={error} /></div>;
  if (!data) return <div className="page">{head}</div>;
  if (!data.available) {
    return <div className="page">{head}<Empty title={tr("This area cannot be read from Odoo")}>
      {tr("The Odoo user of the connection may not read it, or the Odoo app is not installed.")} <span className="muted xs">{data.reason}</span></Empty></div>;
  }

  const rows: any[] = data.employees;
  const lead = metrics[0];
  const chartRows = rows.slice(0, 12);
  return (
    <div className="page">
      {head}
      {rows.length === 0 ? <Empty title={tr("Nothing in this span")}>{tr("No records with an employee were found for these companies in these days.")}</Empty> : <>
        <div className="kpis">
          <div className="kpi"><div className="label">{tr("Employees")}</div><div className="value">{fmtNumber(rows.length, 0)}</div></div>
          {metrics.map((m) => <div className="kpi" key={m.key}>
            <div className="label">{tr(METRIC[m.key] || m.key)}</div>
            <div className="value">{show(data.overall?.[m.key], m.kind)}</div></div>)}
        </div>
        {lead && <div style={{ margin: "20px 0" }}>
          <h3 className="h3">{tr(METRIC[lead.key] || lead.key)}</h3>
          <Chart kind="bar" categories={chartRows.map((r) => r.employee)} format="number"
            series={[{ name: tr(METRIC[lead.key] || lead.key), values: chartRows.map((r) => r[lead.key] ?? null) }]} />
          {rows.length > chartRows.length && <p className="xs muted">{tr("The chart shows the {0} busiest employees; the table has everyone.", { 0: chartRows.length })}</p>}
        </div>}
        <table className="ledger pl fc-table">
          <thead><tr><th>{tr("Employee")}</th>{metrics.map((m) => <th key={m.key} className="num">{tr(METRIC[m.key] || m.key)}</th>)}</tr></thead>
          <tbody>
            {rows.map((r) => <tr key={r.employee}><td>{r.employee}</td>
              {metrics.map((m) => <td key={m.key} className="num">{show(r[m.key], m.kind)}</td>)}</tr>)}
            <tr className="pl-total"><td>{tr("All employees")}</td>
              {metrics.map((m) => <td key={m.key} className="num">{show(data.overall?.[m.key], m.kind)}</td>)}</tr>
          </tbody>
        </table>
        <p className="xs muted" style={{ marginTop: 12 }}>
          {tr("Companies: {0}. Times are those Odoo stores (UTC). An employee is the salesperson, buyer or responsible user on each record; records without one are left out.", { 0: (data.companies || []).join(", ") })}
          {" "}{tr("Measured over {0}.", { 0: `${data.from} → ${data.to}` })}</p>
        {(data.notes || []).map((n: string) => <p key={n} className="notice">{tr(NOTE[n] || n)}</p>)}
        {data.truncated && <p className="notice">{tr("More records than can be read at once matched; shorten the span for exact figures.")}</p>}
      </>}
    </div>
  );
}
