// The company filter: which general ledger (one per company of a connected Odoo, or an imported file) the reports read.
// It is remembered per workspace in this browser and sent as ``?ledger=<id>`` on the reads of the reports
// (see ``api.ts``), so every report follows it, not only the page that shows the picker.
const listeners = new Set<() => void>();
const key = (wsId: string): string => `desk-ledger:${wsId}`;

export function activeLedger(wsId: string): string | null {
  try { return localStorage.getItem(key(wsId)) || null; } catch { return null; }
}

export function setActiveLedger(wsId: string, id: string | null): void {
  try {
    if (id) localStorage.setItem(key(wsId), id); else localStorage.removeItem(key(wsId));
  } catch { /* private mode: the choice lasts until the page is closed */ }
  listeners.forEach((fn) => fn());
}

export function onLedgerChange(fn: () => void): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

// the report reads that take the filter; everything else (datasets, connections, files...) is not about one ledger
const REPORTS = /^\/api\/w\/([^/?]+)\/(overview|review|analysis|close|ledger)(?=[/?]|$)/;

/** ``path`` with ``ledger=`` added when it is a report read and a company is chosen. */
export function withLedger(path: string): string {
  const m = REPORTS.exec(path);
  if (!m || /[?&]ledger=/.test(path)) return path;
  const id = activeLedger(m[1]);
  if (!id) return path;
  return `${path}${path.includes("?") ? "&" : "?"}ledger=${encodeURIComponent(id)}`;
}
