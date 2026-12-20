// Calculations that mirror the server (models.py / services/sync.py) so the app
// shows the right profit and status while offline.
import * as S from "./store.js";

const r2 = (v) => Math.round((Number(v) || 0) * 100) / 100;
const n = (v) => Number(v) || 0;

export function unitCost(item) {
  if (!item || item.cost === null || item.cost === undefined || item.cost === "") return null;
  return Math.round((n(item.cost) / Math.max(n(item.quantity) || 1, 1)) * 10000) / 10000;
}

export function saleCalc(s) {
  const item = S.get("items", s.item_uuid);
  const cancelled = s.status === "cancelled";
  let cogs = null;
  if (s.cogs_override !== null && s.cogs_override !== undefined && s.cogs_override !== "") cogs = n(s.cogs_override);
  else if (cancelled) cogs = 0;
  else if (item && unitCost(item) !== null) cogs = s.restocked ? 0 : r2(unitCost(item) * (n(s.quantity) || 1));
  const gross = cancelled ? 0 : r2(n(s.sale_price) + n(s.shipping_charged));
  const costs = cancelled ? 0 : r2(n(s.marketplace_fees) + n(s.ad_fees) + n(s.shipping_cost) + n(s.other_fees));
  const netBefore = r2(gross - costs - n(s.refund_amount));
  const net = r2(netBefore - (cogs || 0));
  return { cogs, gross, costs, netBefore, net, roi: cogs ? Math.round((net / cogs) * 1000) / 10 : null };
}

/** Item status as the server would compute it (it can't run offline). */
export function itemStatus(item) {
  if (item.status === "written_off") return "written_off";
  const sales = S.all("sales").filter((s) => s.item_uuid === item.uuid && s.status !== "cancelled" && !s.restocked);
  const sold = sales.reduce((a, s) => a + (n(s.quantity) || 1), 0);
  if (sold > 0 && sold >= (n(item.quantity) || 1)) return "sold";
  const active = S.all("listings").some((l) => l.item_uuid === item.uuid && l.status === "active");
  if (active) return "listed";
  if (item.status === "listed" && item._base) return "listed"; // trust the server until we hear otherwise
  return "unlisted";
}

export function qtySold(item) {
  return S.all("sales").filter((s) => s.item_uuid === item.uuid && s.status !== "cancelled" && !s.restocked)
    .reduce((a, s) => a + (n(s.quantity) || 1), 0);
}

export const STATUS_LABEL = { unlisted: "Unlisted", listed: "Listed", sold: "Sold", written_off: "Written off" };

// ------------------------------------------------------------------ formatting
export function money(v, sym) {
  if (v === null || v === undefined || v === "") return "—";
  sym = sym || currency;
  const x = Number(v);
  return (x < 0 ? "-" : "") + sym + Math.abs(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
export let currency = "$";
export function setCurrency(c) { currency = c || "$"; }

export function day(v) {
  if (!v) return "—";
  return String(v).slice(0, 10);
}

export function today() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export function ago(iso) {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

// ------------------------------------------------------------------ periods & summaries
export const PERIODS = { "30d": "Last 30 days", mtd: "This month", ytd: "This year", ly: "Last year", "90d": "Last 90 days", all: "All time" };

export function periodRange(key) {
  const now = new Date();
  const y = now.getFullYear();
  const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const back = (days) => iso(new Date(now.getTime() - days * 86400000));
  switch (key) {
    case "mtd": return [iso(new Date(y, now.getMonth(), 1)), iso(now)];
    case "ytd": return [`${y}-01-01`, iso(now)];
    case "ly": return [`${y - 1}-01-01`, `${y - 1}-12-31`];
    case "30d": return [back(30), iso(now)];
    case "90d": return [back(90), iso(now)];
    default: return ["0000-01-01", "9999-12-31"];
  }
}

export function inRange(dateStr, [a, b]) {
  const d = String(dateStr || "").slice(0, 10);
  return d >= a && d <= b;
}

export function summarize(period) {
  const rng = periodRange(period);
  const sales = S.all("sales").filter((s) => inRange(s.sale_date, rng));
  let gross = 0, net = 0, fees = 0, cogs = 0, missing = 0, count = 0;
  for (const s of sales) {
    const c = saleCalc(s);
    if (s.status !== "cancelled") count++;
    gross += c.gross; net += c.net; fees += c.costs; cogs += c.cogs || 0;
    if (c.cogs === null && s.status !== "cancelled") missing++;
  }
  const expenses = S.all("expenses").filter((e) => inRange(e.expense_date, rng)).reduce((a, e) => a + n(e.amount), 0);
  const miles = S.all("mileage").filter((m) => inRange(m.trip_date, rng)).reduce((a, m) => a + n(m.miles) * (m.round_trip ? 2 : 1), 0);
  return { count, gross: r2(gross), net: r2(net), fees: r2(fees), cogs: r2(cogs), missing, expenses: r2(expenses), miles: Math.round(miles * 10) / 10 };
}

export function inventoryStats() {
  let units = 0, value = 0, unlisted = 0, listed = 0, noCost = 0;
  for (const it of S.all("items")) {
    const st = itemStatus(it);
    if (st !== "unlisted" && st !== "listed") continue;
    const left = Math.max((n(it.quantity) || 1) - qtySold(it), 0);
    units += left;
    const uc = unitCost(it);
    if (uc === null) noCost++; else value += uc * left;
    if (st === "unlisted") unlisted++; else listed++;
  }
  return { units, value: r2(value), unlisted, listed, noCost };
}

export function mileageRate(meta, year) {
  const rates = meta?.mileage_rates || {};
  if (rates[String(year)] !== undefined) return Number(rates[String(year)]);
  const ys = Object.keys(rates);
  if (!ys.length) return 0;
  const closest = ys.reduce((a, b) => (Math.abs(b - year) < Math.abs(a - year) ? b : a));
  return Number(rates[closest]);
}
