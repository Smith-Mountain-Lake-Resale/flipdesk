// FlipDesk app UI: shell, router and screens. Everything reads from the local
// database (store.js) so it works offline; sync.js keeps it in step with the server.
import * as S from "./store.js";
import * as Sync from "./sync.js";
import * as M from "./model.js";
import { Api, ApiError, host, normalizeServer } from "./api.js";
import { startScanner, parseLocationScan } from "./scan.js";
import { iconSvg } from "./icons.js";

export const APP_VERSION = "1.9.0";   // keep in step with /VERSION (tests/test_versions.py checks)

// ================================================================== html helpers
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
class Raw { constructor(s) { this.s = s; } toString() { return this.s; } }
export const raw = (s) => new Raw(s);
function fmt(v) {
  if (v instanceof Raw) return v.s;
  if (Array.isArray(v)) return v.map(fmt).join("");
  if (v === null || v === undefined || v === false) return "";
  return esc(v);
}
export function html(strings, ...vals) {
  let out = "";
  strings.forEach((s, i) => { out += s + (i < vals.length ? fmt(vals[i]) : ""); });
  return raw(out);
}
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const money = (v) => M.money(v);
const opt = (value, label, sel) => html`<option value="${value}" ${sel ? raw("selected") : ""}>${label}</option>`;

export function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("show"), ms);
}

// ------------------------------------------------------------------ modal dialogs
export function modal(content, { onMount } = {}) {
  return new Promise((resolve) => {
    const root = $("#modal-root");
    const bg = document.createElement("div");
    bg.className = "modal-bg";
    bg.innerHTML = `<div class="modal" role="dialog" aria-modal="true">${fmt(content)}</div>`;
    const close = (v) => { bg.remove(); document.removeEventListener("keydown", onKey); resolve(v); };
    const onKey = (e) => { if (e.key === "Escape") close(null); };
    bg.addEventListener("click", (e) => { if (e.target === bg) close(null); });
    document.addEventListener("keydown", onKey);
    root.appendChild(bg);
    bg.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => close(b.dataset.close === "" ? null : b.dataset.close)));
    if (onMount) onMount(bg.firstElementChild, close);
  });
}

export function confirmBox(title, body, { ok = "OK", danger = false } = {}) {
  return modal(html`<h2>${title}</h2><p>${body}</p><div class="actions" style="justify-content:flex-end">
    <button class="btn" data-close="">Cancel</button><button class="btn ${danger ? "danger" : "primary"}" data-close="ok">${ok}</button></div>`).then((v) => v === "ok");
}

export function promptBox(title, { label = "", value = "", ok = "Save", placeholder = "" } = {}) {
  return modal(html`<h2>${title}</h2><form><div class="field"><label>${label}</label><input name="v" value="${value}" placeholder="${placeholder}" autocomplete="off"></div>
    <div class="actions" style="justify-content:flex-end"><button type="button" class="btn" data-close="">Cancel</button><button class="btn primary">${ok}</button></div></form>`,
  { onMount: (el, close) => { const f = $("form", el); const i = $("input", f); setTimeout(() => i.focus(), 30); f.addEventListener("submit", (e) => { e.preventDefault(); close(i.value.trim() || null); }); } });
}

// ------------------------------------------------------------------ eBay listing helpers (sale tiers, Best Offer, linking)
function storeCatName(id) {
  if (!id) return "";
  const c = (ctx.meta?.store_categories || []).find((x) => String(x.id) === String(id));
  return c ? c.name : (String(id) === "1" ? "Other" : `category #${id}`);
}

const DAY = 86400000;
/** Where an active listing is on the store-category sale-tier ladder (mirrors the server's rules). */
function tierInfo(l, it) {
  const t = ctx.meta?.automations?.tiers;
  if (!t || !t.enabled || l.status !== "active" || (it && it.tier_enabled === false)) return null;
  const cur = t.slot === "primary" ? l.store_cat_id : l.store_cat2_id;
  const idx = (t.ids || []).indexOf(String(cur));
  if (idx < 0) return null;
  const next = t.ids[idx + 1] || null;
  const since = Date.parse((it && (it.tier_since || it.listed_at)) || l.start_time || "");
  const left = next && !Number.isNaN(since) ? Math.ceil((since + t.days * DAY - Date.now()) / DAY) : null;
  return { cur: storeCatName(cur), next: next ? storeCatName(next) : null, left, atRelist: t.mode === "at_relist" };
}

function bestOfferInfo(l, it) {
  const b = ctx.meta?.automations?.best_offer;
  if (l.best_offer) return { on: true };
  if (!b || !b.enabled || l.status !== "active" || (it && it.best_offer_enabled === false)) return null;
  const start = Date.parse((it && it.listed_at) || l.start_time || "");
  if (Number.isNaN(start)) return null;
  return { on: false, left: Math.max(0, Math.ceil((start + b.after_days * DAY - Date.now()) / DAY)) };
}

function listingPills(l, it) {
  const out = [];
  const t = tierInfo(l, it);
  if (t) out.push(html`<span class="pill info" title="Store-category sale tier">${t.cur}${t.next ? ` → ${t.next} ${t.left <= 0 ? (t.atRelist ? "at next relist" : "due") : `in ${t.left}d`}` : ""}</span>`);
  else if (l.store_cat2_id || l.store_cat_id) { const n = storeCatName(l.store_cat2_id || l.store_cat_id); if (n) out.push(html`<span class="pill">${n}</span>`); }
  const b = bestOfferInfo(l, it);
  if (b) out.push(b.on ? html`<span class="pill ok">Best Offer</span>` : html`<span class="pill" title="Best Offer turns on automatically">${b.left > 0 ? `Best Offer in ${b.left}d` : "Best Offer due"}</span>`);
  if (l.promoted) out.push(html`<span class="pill warn">promoted</span>`);
  return out;
}

function listingRow(l, it) {
  return html`<div class="li" data-href="#/listings/${l.ebay_item_id}">
    ${l.image_url ? html`<img class="thumb" src="${l.image_url}" referrerpolicy="no-referrer" alt="">` : html`<div class="thumb">${ic("tag")}</div>`}
    <div class="main"><div class="t">${l.title || l.ebay_item_id}</div><div class="s">${l.ebay_item_id} · ${l.status} · ${l.watch_count || 0} watching</div>
      <div class="pills">${listingPills(l, it)}</div></div><div class="r">${money(l.price)}</div></div>`;
}

async function needOnline(what) {
  if (apiLevel() < 2) { toast(`${what} needs FlipDesk server 1.8 or newer`); return null; }
  try { return await Sync.client(); } catch (e) { toast(e.message || "Not connected"); return null; }
}

async function doLink(itemUuid, ebayId) {
  const api = await needOnline("Linking");
  if (!api) return false;
  if (!S.getRaw("items", itemUuid)?.version) await Sync.syncNow();   // a brand-new item has to reach the server first
  try {
    const r = await api.post("/api/v1/actions/link", { item_uuid: itemUuid, ebay_item_id: ebayId });
    toast(r.message || "Linked");
    await Sync.syncNow();
    return true;
  } catch (e) {
    toast(e.kind === "offline" ? "Linking needs a connection to your server." : e.message);
    return false;
  }
}

async function linkFromItem(it) {
  const words = new Set(String(it.title || "").toLowerCase().match(/[a-z0-9]+/g) || []);
  const score = (l) => { const w = String(l.title || "").toLowerCase().match(/[a-z0-9]+/g) || []; return w.filter((x) => words.has(x)).length / Math.max(w.length, 1); };
  const rows = S.all("listings").filter((l) => l.status === "active" && l.item_uuid !== it.uuid)
    .map((l) => { const owner = l.item_uuid ? S.get("items", l.item_uuid) : null; return { l, owner, sc: score(l) + (owner ? 0 : 0.5) }; })
    .sort((a, b) => b.sc - a.sc)
    .map(({ l, owner }) => ({ value: l.ebay_item_id, label: l.title || l.ebay_item_id, sub: `${l.ebay_item_id} · ${money(l.price)}${owner ? ` · now on “${owner.title}”` : ""}`, search: `${l.title} ${l.sku || ""} ${l.ebay_item_id}`.toLowerCase() }));
  const v = await pickBox(`Link “${it.title}” to…`, rows, { empty: "No active listings match" });
  if (!v || v === "__none") return;
  if (await doLink(it.uuid, v)) route();
}

async function linkFromListing(l) {
  const words = new Set(String(l.title || "").toLowerCase().match(/[a-z0-9]+/g) || []);
  const score = (i) => { const w = String(i.title || "").toLowerCase().match(/[a-z0-9]+/g) || []; return w.filter((x) => words.has(x)).length / Math.max(w.length, 1); };
  const rows = S.all("items").filter((i) => { const st = M.itemStatus(i); return (st === "unlisted" || st === "listed") && i.uuid !== l.item_uuid; })
    .map((i) => ({ i, onEbay: S.all("listings").some((x) => x.item_uuid === i.uuid && x.status === "active") }))
    .sort((a, b) => a.onEbay - b.onEbay || score(b.i) - score(a.i))
    .map(({ i }) => i)
    .map((i) => ({ value: i.uuid, label: i.title, sub: [i.id ? `#${i.id}` : "new", i.sku, i.storage_location, i.cost !== null && i.cost !== undefined ? `cost ${money(i.cost)}` : "no cost"].filter(Boolean).join(" · "), search: `${i.title} ${i.sku || ""} ${i.storage_location || ""} ${i.id || ""}`.toLowerCase() }));
  const v = await pickBox(`Link “${l.title}” to an inventory item`, rows, { empty: "No in-stock items match" });
  if (!v || v === "__none") return;
  if (await doLink(v, l.ebay_item_id)) go(`#/inventory/${v}`);
}

/** Ask the server for a one-time PDF link and open it in the system browser / PDF viewer. */
async function printPdf(body, what) {
  const api = await needOnline(`Printing ${what}`);
  if (!api) return;
  try {
    const r = await api.post("/api/v1/print-link", body);
    await host.openExternal(r.url);
    toast(`Opening the ${what} PDF…`);
  } catch (e) { toast(e.kind === "offline" ? "Printing needs a connection to your server." : e.message); }
}

/** Search-and-pick dialog for items / locations. */
function pickBox(title, rows, { empty = "Nothing found", allowNone = false } = {}) {
  const render = (q) => {
    const ql = q.trim().toLowerCase();
    const hits = (ql ? rows.filter((r) => r.search.includes(ql)) : rows).slice(0, 80);
    return hits.length ? hits.map((r) => html`<div class="li" data-pick="${r.value}"><div class="main"><div class="t">${r.label}</div><div class="s">${r.sub || ""}</div></div></div>`)
      : html`<div class="empty">${empty}</div>`;
  };
  return modal(html`<h2>${title}</h2><input type="search" placeholder="Search…" autofocus>
    <div class="list" style="margin-top:8px;max-height:52vh;overflow:auto"></div>
    <div class="actions" style="justify-content:flex-end">${allowNone ? html`<button class="btn" data-close="__none">None</button>` : ""}<button class="btn" data-close="">Cancel</button></div>`,
  { onMount: (el, close) => {
    const list = $(".list", el), input = $("input", el);
    const draw = () => { list.innerHTML = fmt(render(input.value)); $$("[data-pick]", list).forEach((d) => d.addEventListener("click", () => close(d.dataset.pick))); };
    input.addEventListener("input", draw); draw(); setTimeout(() => input.focus(), 30);
  } });
}

// ================================================================== state & boot
const ctx = { meta: null, user: null, server: "", info: {} };

async function boot() {
  await S.open();
  await S.loadAll();
  ctx.info = await host.info().catch(() => ({}));
  ctx.server = await S.getMeta("server", "");
  ctx.user = await S.getMeta("user", null);
  ctx.meta = await S.getMeta("server_meta", null);
  M.setCurrency(ctx.meta?.currency_symbol);
  Sync.onStatus(drawSyncPill);
  Sync.onData(() => {
    S.getMeta("server_meta").then((m) => { ctx.meta = m; M.setCurrency(m?.currency_symbol); });
    if (!editing()) route();
  });
  window.addEventListener("hashchange", route);
  window.__fdDeepLink = (url) => handleDeepLink(url);
  $("#app").classList.remove("booting");
  if (await S.getMeta("token")) Sync.startAuto();
  route();
  const pendingLink = window.__fdPendingDeepLink;
  if (pendingLink) { window.__fdPendingDeepLink = null; handleDeepLink(pendingLink); }
}

function editing() {
  const f = $("#view form[data-dirty]");
  return !!f;
}

// ================================================================== layout
const ic = (name, cls) => raw(iconSvg(name, cls));
const apiLevel = () => Number(ctx.meta?.server?.api || 1);      // 2+ = FlipDesk server 1.8 or newer
// [hash, icon, label]  — grouped like the web app's menu
const NAV_GROUPS = [
  [null, [["#/", "home", "Dashboard"]]],
  ["Inventory", [["#/inventory", "box", "Inventory"], ["#/listings", "tag", "eBay listings"], ["#/locations", "shelf", "Locations & labels"],
    ["#/scan", "scan", "Scan a label"], ["#/count", "check", "Shelf count sheet"], ["#/bulk", "layers", "Bulk buys"]]],
  ["Money", [["#/sales", "dollar", "Sales"], ["#/expenses", "receipt", "Expenses"], ["#/mileage", "car", "Mileage"]]],
  ["App", [["#/notifications", "bell", "Alerts"], ["#/settings", "sliders", "Settings & sync"]]],
];
const NAV = NAV_GROUPS.flatMap(([, rows]) => rows);
const NEW_MENU = [["#/inventory/new", "box", "Add item"], ["#/sales/new", "dollar", "Record a sale"], ["#/expenses/new", "receipt", "Add expense"],
  ["#/mileage/new", "car", "Log a trip"], ["#/locations?new=1", "shelf", "New location"], ["#/bulk/new", "layers", "Bulk buy"], ["#/scan", "scan", "Scan a label"]];
const TABS = [["#/", "home", "Home"], ["#/inventory", "box", "Inventory"], ["#/scan", "scan", "Scan"], ["#/sales", "dollar", "Sales"], ["#/more", "more", "More"]];
const pref = {
  get(k, d) { try { const v = localStorage.getItem("fd." + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("fd." + k, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};
if (pref.get("rail", false)) document.documentElement.classList.add("rail");

function sectionOf(hash) {
  for (const [g, rows] of NAV_GROUPS) if (g && rows.some(([h]) => hash.startsWith(h))) return g;
  return "";
}

function drawChrome(title, { back = null, actions = "", bare = false } = {}) {
  if (bare) {   // connect screen: no menu until the app is set up
    $("#side").innerHTML = ""; $("#tabs").innerHTML = "";
    $("#top").innerHTML = fmt(html`<div class="title"><span class="crumb-t">${title}</span></div>`);
    return;
  }
  const here = location.hash || "#/";
  const on = (h) => (h === "#/" ? here === "#/" || here === "" : here === h || here.startsWith(h + "/") || here.startsWith(h + "?"));
  const closed = pref.get("navClosed", []);
  const group = (g, rows) => {
    const links = rows.map(([h, i, l]) => html`<a href="${h}" class="${on(h) ? "on" : ""}" title="${l}">${ic(i)}<span class="lbl">${l}</span></a>`);
    if (!g) return links;
    const active = rows.some(([h]) => on(h));
    return html`<details class="grp ${active ? "here" : ""}" data-grp="${g}" ${active || !closed.includes(g) ? raw("open") : ""}><summary><span class="lbl">${g}</span>${ic("chevron", "chev")}</summary>${links}</details>`;
  };
  $("#side").innerHTML = fmt(html`<div class="side-head"><a class="brand" href="#/"><img src="icons/icon.svg" alt=""><span class="lbl">FlipDesk</span></a>
      <button class="icon-btn rail-toggle" id="railbtn" title="Collapse menu" aria-label="Collapse menu">${ic("collapse")}</button></div>
    <button class="side-search" data-palette title="Search (Ctrl K)">${ic("search")}<span class="lbl">Search…</span><kbd class="lbl">Ctrl K</kbd></button>
    <nav>${NAV_GROUPS.map(([g, rows]) => group(g, rows))}
      ${ctx.server ? html`<a href="#" id="openweb" title="Open the web app">${ic("cloud")}<span class="lbl">Open web app</span></a>` : ""}</nav>
    <div class="foot lbl">${ctx.user ? html`<div class="who">${ic("user")}<span>${ctx.user.display_name || ctx.user.username}</span></div>` : ""}<div class="small srv">${ctx.server.replace(/^https?:\/\//, "")}</div></div>`);
  const tabOn = (h) => on(h) || (h === "#/more" && !TABS.slice(0, 4).some(([t]) => on(t)) && here !== "#/" && here !== "");
  $("#tabs").innerHTML = fmt(TABS.map(([h, i, l]) => html`<a href="${h}" class="${tabOn(h) ? "on" : ""} ${h === "#/scan" ? "scan" : ""}">${ic(i)}<span>${l}</span></a>`));
  const sec = sectionOf(here);
  $("#top").innerHTML = fmt(html`${back ? html`<a class="icon-btn back" href="${back}" aria-label="Back">${ic("chevron")}</a>` : ""}
    <div class="title">${sec && sec !== title ? html`<span class="crumb-sec">${sec}</span><span class="crumb-sep">›</span>` : ""}<span class="crumb-t">${title}</span></div>${actions}
    <button class="icon-btn top-search" data-palette aria-label="Search">${ic("search")}</button>
    <details class="newmenu"><summary class="btn primary sm" aria-label="Create new">${ic("plus")}<span class="hide-m">New</span></summary>
      <div class="menu-pop">${NEW_MENU.map(([h, i, l]) => html`<a href="${h}">${ic(i)}${l}</a>`)}</div></details>
    <span class="syncpill" id="syncpill" title="Sync now"></span>`);
  $("#syncpill").addEventListener("click", () => { Sync.syncNow().then(() => { if (Sync.status.lastError) toast(Sync.status.lastError); }); });
  $("#railbtn").addEventListener("click", () => pref.set("rail", document.documentElement.classList.toggle("rail")));
  $("#openweb")?.addEventListener("click", (e) => { e.preventDefault(); host.openExternal(ctx.server); });
  $$("#side details.grp").forEach((d) => d.addEventListener("toggle", () => {
    const set = new Set(pref.get("navClosed", []));
    if (d.open) set.delete(d.dataset.grp); else set.add(d.dataset.grp);
    pref.set("navClosed", [...set]);
  }));
  drawSyncPill(Sync.status);
}

// "+ New" menu: close when clicking elsewhere or choosing an entry
document.addEventListener("click", (e) => {
  $$("details.newmenu[open]").forEach((d) => { if (!d.contains(e.target) || e.target.closest(".menu-pop a")) d.open = false; });
  if (e.target.closest("[data-palette]")) { e.preventDefault(); openPalette(); }
});

// ------------------------------------------------------------------ search everything (works offline)
function searchLocal(q) {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  const hit = (...vals) => { const t = vals.filter((v) => v !== null && v !== undefined).join(" ").toLowerCase(); return words.every((w) => t.includes(w)); };
  const groups = [];
  const take = (label, rows, n) => { if (rows.length) groups.push({ label, rows: rows.slice(0, n) }); };
  take("Create", NEW_MENU.filter(([, , l]) => hit(l)).map(([h, i, l]) => ({ href: h, icon: i, label: l })), 3);
  take("Go to", NAV.filter(([h, , l]) => hit(l, sectionOf(h))).map(([h, i, l]) => ({ href: h, icon: i, label: l, sub: sectionOf(h) })), 5);
  if (q.length < 2) return groups;
  take("Inventory", S.all("items").filter((i) => hit(i.title, i.sku, i.storage_location, i.brand, i.id ? "#" + i.id : "", i.current_ebay_item_id))
    .map((i) => ({ href: `#/inventory/${i.uuid}`, icon: "box", label: i.title, sub: [M.STATUS_LABEL[M.itemStatus(i)], i.sku, i.storage_location, i.cost !== null && i.cost !== undefined ? money(i.cost) : ""].filter(Boolean).join(" · ") })), 6);
  take("eBay listings", S.all("listings").filter((l) => hit(l.title, l.sku, l.ebay_item_id))
    .map((l) => ({ href: `#/listings/${l.ebay_item_id}`, icon: "tag", img: l.image_url, label: l.title || l.ebay_item_id, sub: `${l.ebay_item_id} · ${money(l.price)} · ${l.status}` })), 5);
  take("Locations", S.all("locations").filter((l) => hit(l.name, l.code, l.description))
    .map((l) => ({ href: `#/locations/${l.uuid}`, icon: "shelf", label: l.name, sub: l.code || "" })), 5);
  take("Sales", S.all("sales").filter((x) => hit(x.title, x.order_id, x.marketplace))
    .sort((a, b) => String(b.sale_date).localeCompare(String(a.sale_date)))
    .map((x) => ({ href: `#/sales/${x.uuid}`, icon: "dollar", label: x.title || "Sale", sub: `${M.day(x.sale_date)} · ${x.marketplace} · ${money(x.sale_price)}` })), 5);
  take("Expenses", S.all("expenses").filter((x) => hit(x.vendor, x.description, x.category))
    .map((x) => ({ href: `#/expenses/${x.uuid}`, icon: "receipt", label: x.vendor || x.description || x.category, sub: `${M.day(x.expense_date)} · ${money(x.amount)}` })), 4);
  take("Bulk buys", S.all("bulk_buys").filter((x) => hit(x.name, x.source)).map((x) => ({ href: `#/bulk/${x.uuid}`, icon: "layers", label: x.name, sub: M.day(x.purchase_date) })), 3);
  return groups;
}

function openPalette() {
  if ($(".palette")) return;
  const last = document.activeElement;
  const el = document.createElement("div");
  el.className = "palette";
  el.setAttribute("role", "dialog"); el.setAttribute("aria-modal", "true"); el.setAttribute("aria-label", "Search");
  el.innerHTML = fmt(html`<div class="pal-box"><div class="pal-in">${ic("search")}<input type="search" placeholder="Search items, listings, locations, sales…" autocomplete="off" spellcheck="false" aria-label="Search"><kbd>Esc</kbd></div>
    <div class="pal-list" role="listbox"></div><div class="pal-foot small muted">Searches what's on this device, so it works offline · ↑ ↓ Enter</div></div>`);
  document.body.appendChild(el);
  const input = $("input", el), list = $(".pal-list", el);
  let rows = [], sel = 0;
  const close = () => { el.remove(); document.removeEventListener("keydown", onKey, true); last?.focus?.(); };
  const mark = () => { $$(".pal-row", list).forEach((r) => r.classList.toggle("on", +r.dataset.i === sel)); $(".pal-row.on", list)?.scrollIntoView({ block: "nearest" }); };
  const draw = () => {
    const groups = searchLocal(input.value.trim());
    rows = []; let h = "";
    for (const g of groups) {
      h += fmt(html`<div class="pal-grp">${g.label}</div>`);
      for (const r of g.rows) {
        const i = rows.length; rows.push(r);
        h += fmt(html`<a class="pal-row" data-i="${i}" href="${r.href}"><span class="pal-ic">${r.img ? html`<img src="${r.img}" alt="" referrerpolicy="no-referrer">` : ic(r.icon)}</span><div><div class="t">${r.label}</div>${r.sub ? html`<div class="s">${r.sub}</div>` : ""}</div></a>`);
      }
    }
    list.innerHTML = h || fmt(html`<div class="empty">No matches on this device</div>`);
    sel = 0; mark();
  };
  const onKey = (e) => {
    if (e.key === "Escape") { e.preventDefault(); close(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(sel + 1, rows.length - 1); mark(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(sel - 1, 0); mark(); }
    else if (e.key === "Enter" && e.target === input) { e.preventDefault(); if (rows[sel]) { close(); go(rows[sel].href); } }
  };
  document.addEventListener("keydown", onKey, true);
  input.addEventListener("input", draw);
  list.addEventListener("click", (e) => { if (e.target.closest(".pal-row")) close(); });
  el.addEventListener("mousedown", (e) => { if (e.target === el) close(); });
  draw(); input.focus();
}

document.addEventListener("keydown", (e) => {
  const typing = e.target.closest?.("input,textarea,select,[contenteditable]");
  if ((e.key === "k" || e.key === "K") && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if ($("#side")?.innerHTML) openPalette(); }
  else if (e.key === "/" && !typing && !$(".palette") && $("#side")?.innerHTML) { e.preventDefault(); openPalette(); }
});

function drawSyncPill(st) {
  const el = $("#syncpill");
  if (!el) return;
  let cls = "ok", text = st.lastSync ? `Synced ${M.ago(st.lastSync)}` : "Not synced";
  if (st.running) { cls = "spin"; text = st.phase || "Syncing…"; }
  else if (st.needsSignIn) { cls = "bad"; text = "Sign in again"; }
  else if (st.online === false) { cls = "warn"; text = "Offline"; }
  else if (st.lastError) { cls = "bad"; text = "Sync problem"; }
  if (!st.running && st.pending) text += ` · ${st.pending} to send`;
  el.innerHTML = fmt(html`<span class="dot ${cls}"></span><span class="pilltxt">${text}</span>`);
}

function show(title, body, opts = {}) {
  drawChrome(title, opts);
  $("#view").innerHTML = fmt(body);
  $("#view").scrollTop = 0;
}

// ================================================================== router
const routes = [];
const on = (re, fn) => routes.push([re, fn]);

async function route() {
  const hash = location.hash.replace(/^#/, "") || "/";
  const [path, qs] = hash.split("?");
  const q = Object.fromEntries(new URLSearchParams(qs || ""));
  if (!(await S.getMeta("token")) && path !== "/connect") return pageConnect(q);
  for (const [re, fn] of routes) {
    const m = path.match(re);
    if (m) {
      try { await fn(q, ...m.slice(1)); } catch (e) { console.error(e); show("Error", html`<div class="flash err">${e.message || e}</div>`); }
      wire();
      return;
    }
  }
  show("Not found", html`<div class="empty">Page not found. <a href="#/">Go home</a></div>`);
}

function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }

/** Wire up common behaviours after every render. */
function wire() {
  $$("#view [data-href]").forEach((el) => el.addEventListener("click", (e) => { if (e.target.closest("a,button,input,select")) return; go(el.dataset.href); }));
  $$("#view [data-external]").forEach((el) => el.addEventListener("click", (e) => { e.preventDefault(); host.openExternal(el.dataset.external); }));
  $$("#view form").forEach((f) => f.addEventListener("input", () => f.setAttribute("data-dirty", "1")));
  $$("#view img[data-src]").forEach(loadPhoto);
}

async function loadPhoto(img) {
  const url = img.dataset.src;
  try {
    let d = await S.getFile(url);
    if (!d) {
      const api = await Sync.client();
      d = await api.fileDataUrl(url);
      await S.putFile(url, d);
    }
    img.src = d;
  } catch { img.replaceWith(Object.assign(document.createElement("div"), { className: img.className.includes("thumb") ? "thumb" : "photo muted", textContent: "📷" })); }
}

async function photoTag(entity, rec, cls) {
  const pend = await S.pendingUpload(entity, rec.uuid, entity === "items" ? "photo" : "receipt");
  if (pend) return html`<img class="${cls}" src="data:${pend.type};base64,${pend.b64}" alt="">`;
  const url = rec.photo_url || rec.receipt_url;
  if (url) return html`<img class="${cls}" data-src="${url}" alt="">`;
  if (rec.image_url) return html`<img class="${cls}" src="${rec.image_url}" alt="" referrerpolicy="no-referrer">`;
  return cls.includes("thumb") ? html`<div class="thumb">${ic("box")}</div>` : "";
}

// ------------------------------------------------------------------ form helpers
function formValues(form) {
  const out = {};
  for (const el of form.elements) {
    if (!el.name || el.disabled || el.type === "file" || el.type === "submit") continue;
    const t = el.dataset.type || "str";
    let v;
    if (el.type === "checkbox") v = el.checked;
    else v = el.value.trim();
    if (t === "num") v = v === "" ? null : Number(String(v).replace(/[^0-9.\-]/g, ""));
    if (t === "int") v = v === "" ? null : parseInt(v, 10);
    if (t === "str" && v === "") v = null;
    out[el.name] = v;
  }
  return out;
}

const F = {
  text: (name, label, v, extra = "") => html`<div class="field"><label>${label}</label><input name="${name}" value="${v ?? ""}" ${raw(extra)}></div>`,
  num: (name, label, v, extra = "") => html`<div class="field"><label>${label}</label><input name="${name}" data-type="num" inputmode="decimal" type="number" step="0.01" value="${v ?? ""}" ${raw(extra)}></div>`,
  int: (name, label, v, extra = "") => html`<div class="field"><label>${label}</label><input name="${name}" data-type="int" inputmode="numeric" type="number" step="1" min="1" value="${v ?? ""}" ${raw(extra)}></div>`,
  date: (name, label, v, extra = "") => html`<div class="field"><label>${label}</label><input name="${name}" type="date" value="${M.day(v) === "—" ? "" : M.day(v)}" ${raw(extra)}></div>`,
  area: (name, label, v, extra = "") => html`<div class="field"><label>${label}</label><textarea name="${name}" ${raw(extra)}>${v ?? ""}</textarea></div>`,
  check: (name, label, v, extra = "") => html`<label class="check"><input type="checkbox" name="${name}" ${v ? raw("checked") : ""} ${raw(extra)}>${label}</label>`,
  select: (name, label, options, v, extra = "") => html`<div class="field"><label>${label}</label><select name="${name}" ${raw(extra)}>${options.map(([val, l]) => opt(val, l, String(val ?? "") === String(v ?? "")))}</select></div>`,
};

// ---- plugin fields (custom_fields in /meta, values in item.custom) — FlipDesk server 1.9+
const customSections = () => (apiLevel() >= 3 && ctx.meta?.custom_fields) || [];

function customDisplay(f, v) {
  if (v === null || v === undefined || v === "") return "";
  if (f.type === "bool") return v ? "Yes" : "";
  return f.unit ? `${v} ${f.unit}` : String(v);
}

function customInputs(it) {
  const vals = it?.custom || {};
  return customSections().map((s) => html`<div class="card"><h3>${s.title}</h3>${s.description ? html`<p class="small muted">${s.description}</p>` : ""}
    <div class="fgrid">${s.fields.map((f) => {
      const n = "cf:" + f.key, v = vals[f.key];
      const lab = f.label + (f.required ? " *" : "") + (f.unit ? ` (${f.unit})` : "");
      const full = f.width === "full" ? raw(' style="grid-column:1/-1"') : "";
      if (f.type === "bool") return html`<label class="check"${full}><input type="checkbox" name="${n}" ${v ? raw("checked") : ""}>${f.label}</label>`;
      if (f.type === "select") return html`<div class="field"${full}><label>${lab}</label><select name="${n}">${[["", "—"], ...f.options.map((o) => [o, o])].map(([val, l]) => opt(val, l, String(val) === String(v ?? "")))}</select></div>`;
      if (f.type === "textarea") return html`<div class="field" style="grid-column:1/-1"><label>${lab}</label><textarea name="${n}" placeholder="${f.placeholder || ""}">${v ?? ""}</textarea></div>`;
      const typ = f.type === "number" ? 'type="number" step="any" inputmode="decimal" data-type="num"' : f.type === "integer" ? 'type="number" step="1" inputmode="numeric" data-type="int"' : f.type === "date" ? 'type="date"' : "";
      return html`<div class="field"${full}><label>${lab}</label><input name="${n}" ${raw(typ)} value="${v ?? ""}" placeholder="${f.placeholder || ""}">${f.help ? html`<div class="help small muted">${f.help}</div>` : ""}</div>`;
    })}</div></div>`);
}

/** Move the cf:* form values into d.custom (keeping values of plugins this form didn't show). */
function takeCustom(d, it) {
  const keys = Object.keys(d).filter((k) => k.startsWith("cf:"));
  if (!keys.length) return;
  const c = { ...(it?.custom || {}) };
  for (const k of keys) {
    const key = k.slice(3), v = d[k];
    delete d[k];
    if (v === null || v === "" || v === false || (typeof v === "number" && Number.isNaN(v))) delete c[key]; else c[key] = v;
  }
  const req = customSections().flatMap((s) => s.fields).filter((f) => f.required && (c[f.key] === undefined));
  if (req.length) throw new Error(`${req[0].label} is required`);
  d.custom = c;
}

function customDetails(it) {
  const vals = it.custom || {};
  return customSections().map((s) => {
    const rows = s.fields.filter((f) => customDisplay(f, vals[f.key]) !== "");
    return rows.length ? html`<div class="card"><h3>${s.title}</h3><dl class="kv">${rows.map((f) => html`<dt>${f.label}</dt><dd style="white-space:pre-wrap">${customDisplay(f, vals[f.key])}</dd>`)}</dl></div>` : "";
  });
}

async function readImage(file, maxSide = 1600) {
  // Downscale big camera photos so they sync quickly and don't fill the device.
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = rej; i.src = url; });
    const scale = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
    const c = document.createElement("canvas");
    c.width = Math.round(img.naturalWidth * scale); c.height = Math.round(img.naturalHeight * scale);
    c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
    const data = c.toDataURL("image/jpeg", 0.85);
    return { type: "image/jpeg", b64: data.split(",")[1], name: (file.name || "photo").replace(/\.[^.]+$/, "") + ".jpg" };
  } catch {
    const buf = new Uint8Array(await file.arrayBuffer());
    let s = ""; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
    return { type: file.type || "application/octet-stream", b64: btoa(s), name: file.name || "file" };
  } finally { URL.revokeObjectURL(url); }
}

async function saved(msg, hash) {
  Sync.soon();
  toast(msg);
  if (hash) go(hash);
}

function errBanner(rec) {
  return rec && rec._err ? html`<div class="flash err"><b>Not synced:</b> ${rec._err}<div class="small">Fix it and save again, or discard your changes in Settings → Waiting to sync.</div></div>` : "";
}

function pendingPill(entity, rec) {
  if (!rec) return "";
  if (rec._err) return html` <span class="pill bad">not synced</span>`;
  if (S.isDirty(entity, rec)) return html` <span class="pill warn" title="Saved on this device; will sync">pending</span>`;
  return "";
}

// ================================================================== dashboard
on(/^\/$/, async (q) => {
  const period = q.p || "mtd";
  const sm = M.summarize(period), inv = M.inventoryStats();
  const recent = S.all("sales").sort((a, b) => String(b.sale_date).localeCompare(String(a.sale_date))).slice(0, 8);
  const st = Sync.status;
  show("Dashboard", html`
    ${st.needsSignIn ? html`<div class="flash err">This device was signed out by the server. <a href="#/connect?reauth=1">Sign in again</a> — your unsynced changes are kept.</div>` : ""}
    <div class="chips">${Object.entries(M.PERIODS).map(([k, l]) => html`<a class="chip ${k === period ? "on" : ""}" href="#/?p=${k}">${l}</a>`)}</div>
    <div class="grid g4">
      <div class="card kpi"><div class="l">Sales</div><div class="v">${sm.count}</div><div class="small muted">${money(sm.gross)} gross</div></div>
      <div class="card kpi"><div class="l">Net profit</div><div class="v ${sm.net < 0 ? "neg" : "pos"}">${money(sm.net)}</div><div class="small muted">${money(sm.fees)} fees · ${money(sm.cogs)} COGS</div></div>
      <div class="card kpi"><div class="l">Expenses</div><div class="v">${money(sm.expenses)}</div><div class="small muted">${sm.miles} business miles</div></div>
      <div class="card kpi"><div class="l">Inventory on hand</div><div class="v">${inv.units}</div><div class="small muted">${money(inv.value)} at cost · ${inv.unlisted} unlisted</div></div>
    </div>
    ${sm.missing ? html`<div class="flash warn">${sm.missing} sale(s) in this period have no cost of goods yet. <a href="#/sales?missing=cost">Fill them in</a></div>` : ""}
    <div class="grid g2">
      <div class="card"><div class="row"><h2>Recent sales</h2><span class="spacer"></span><a href="#/sales/new" class="btn sm">+ Record sale</a></div>
        ${recent.length ? html`<div class="list">${recent.map(saleRow)}</div>` : html`<div class="empty">No sales yet.</div>`}</div>
      <div class="card"><h2>Quick actions</h2><div class="grid" style="grid-template-columns:1fr 1fr">
        <a class="btn qa" href="#/inventory/new">${ic("box")}Add item</a><a class="btn qa" href="#/sales/new">${ic("dollar")}Record sale</a>
        <a class="btn qa" href="#/expenses/new">${ic("receipt")}Add expense</a><a class="btn qa" href="#/mileage/new">${ic("car")}Log trip</a>
        <a class="btn qa" href="#/scan">${ic("scan")}Scan a label</a><a class="btn qa" href="#/inventory?status=unlisted">${ic("layers")}Death pile (${inv.unlisted})</a>
        ${apiLevel() >= 2 ? html`<a class="btn qa" href="#/listings?s=unlinked">${ic("link")}Unlinked listings (${S.all("listings").filter((l) => l.status === "active" && !l.item_uuid).length})</a><a class="btn qa" href="#/count">${ic("check")}Shelf count sheet</a>` : ""}</div>
        <p class="small muted" style="margin-top:12px">${inv.noCost ? `${inv.noCost} item(s) in stock have no cost. ` : ""}Everything you enter is saved on this device first and syncs automatically.</p></div>
    </div>`);
});

function saleRow(s) {
  const c = M.saleCalc(s);
  return html`<div class="li" data-href="#/sales/${s.uuid}"><div class="main"><div class="t">${s.title || "Sale"}</div>
    <div class="s">${M.day(s.sale_date)} · ${s.marketplace}${s.status !== "completed" ? ` · ${s.status.replace("_", " ")}` : ""}${pendingPill("sales", s)}</div></div>
    <div class="r"><div>${money(c.gross)}</div><div class="small ${c.net < 0 ? "neg" : "pos"}">${c.cogs === null && s.status !== "cancelled" ? "no cost" : money(c.net)}</div></div></div>`;
}

// ================================================================== inventory
on(/^\/inventory$/, async (q) => {
  const status = q.status || "active";
  const term = (q.q || "").toLowerCase();
  let rows = S.all("items").map((it) => ({ it, st: M.itemStatus(it) }));
  if (status === "active") rows = rows.filter((r) => r.st === "unlisted" || r.st === "listed");
  else if (status !== "all") rows = rows.filter((r) => r.st === status);
  if (term) rows = rows.filter(({ it }) => [it.title, it.sku, it.storage_location, it.brand, it.source, it.notes, String(it.id || ""), ...Object.values(it.custom || {})].some((v) => String(v ?? "").toLowerCase().includes(term)));
  if (q.nocost) rows = rows.filter(({ it }) => it.cost === null || it.cost === undefined);
  rows.sort((a, b) => String(b.it.created_at || "").localeCompare(String(a.it.created_at || "")));
  const counts = { active: 0, unlisted: 0, listed: 0, sold: 0, written_off: 0, all: 0 };
  for (const it of S.all("items")) { const st = M.itemStatus(it); counts[st]++; counts.all++; if (st === "unlisted" || st === "listed") counts.active++; }
  const shown = rows.slice(0, 300);
  const thumbs = await Promise.all(shown.map(({ it }) => photoTag("items", it, "thumb")));
  show("Inventory", html`
    <form class="toolbar" id="invsearch"><input type="search" name="q" value="${q.q || ""}" placeholder="Search title, SKU, location…"><a class="btn primary hide-m" href="#/inventory/new">+ Add item</a></form>
    <div class="chips">${[["active", "In stock"], ["unlisted", "Unlisted"], ["listed", "Listed"], ["sold", "Sold"], ["written_off", "Written off"], ["all", "All"]].map(([k, l]) => html`<a class="chip ${k === status ? "on" : ""}" href="#/inventory?status=${k}${q.q ? "&q=" + encodeURIComponent(q.q) : ""}">${l} ${counts[k]}</a>`)}</div>
    <div class="card" style="padding:4px 12px">${shown.length ? html`<div class="list">${shown.map(({ it, st }, i) => html`
      <div class="li" data-href="#/inventory/${it.uuid}">${thumbs[i]}<div class="main"><div class="t">${it.title}</div>
      <div class="s">${[it.sku, it.storage_location, it.source].filter(Boolean).join(" · ") || "—"}${pendingPill("items", it)}</div></div>
      <div class="r"><span class="pill ${st === "sold" ? "ok" : st === "listed" ? "info" : st === "written_off" ? "bad" : ""}">${M.STATUS_LABEL[st]}</span>
      <div class="small muted">${it.cost === null || it.cost === undefined ? "no cost" : money(it.cost)}</div></div></div>`)}</div>
      ${rows.length > shown.length ? html`<p class="small muted">Showing ${shown.length} of ${rows.length}. Search to narrow down.</p>` : ""}` : html`<div class="empty">No items here.</div>`}</div>
    <a class="fab" href="#/inventory/new" aria-label="Add item">+</a>`);
  $("#invsearch").addEventListener("submit", (e) => { e.preventDefault(); const v = new FormData(e.target).get("q"); go(`#/inventory?status=${status}&q=${encodeURIComponent(v)}`); });
  $("#invsearch input").addEventListener("search", (e) => { if (!e.target.value) go(`#/inventory?status=${status}`); });
});

on(/^\/inventory\/new$/, async (q) => itemForm(null, q));
on(/^\/inventory\/([\w-]+)\/edit$/, async (q, u) => itemForm(S.get("items", u), q));

on(/^\/inventory\/([\w-]+)$/, async (q, u) => {
  const it = S.get("items", u);
  if (!it) return show("Item", html`<div class="empty">This item isn't on this device (it may have been deleted). <a href="#/inventory">Back to inventory</a></div>`, { back: "#/inventory" });
  const st = M.itemStatus(it);
  const sales = S.all("sales").filter((s) => s.item_uuid === u);
  const listings = S.all("listings").filter((l) => l.item_uuid === u);
  const bulk = S.get("bulk_buys", it.bulk_buy_uuid);
  const photo = await photoTag("items", it, "photo");
  show(it.title, html`${errBanner(it)}
    <div class="grid g2"><div>
      <div class="card">${photo ? html`<div style="margin-bottom:12px">${photo}</div>` : ""}
        <div class="row"><span class="pill ${st === "sold" ? "ok" : st === "listed" ? "info" : st === "written_off" ? "bad" : ""}">${M.STATUS_LABEL[st]}</span>${pendingPill("items", it)}${it.id ? html`<span class="small muted">#${it.id}</span>` : ""}</div>
        <h2 style="margin-top:8px">${it.title}</h2>
        <dl class="kv">
          <dt>SKU</dt><dd class="mono">${it.sku || "—"}</dd>
          <dt>Cost</dt><dd>${money(it.cost)}${(it.quantity || 1) > 1 ? html` <span class="muted small">(${money(M.unitCost(it))} each × ${it.quantity})</span>` : ""}</dd>
          <dt>Location</dt><dd>${it.location_uuid ? html`<a href="#/locations/${it.location_uuid}">${it.storage_location || S.get("locations", it.location_uuid)?.name || "—"}</a>` : "—"}</dd>
          <dt>Source</dt><dd>${it.source || "—"}</dd><dt>Bought</dt><dd>${M.day(it.purchase_date)}</dd>
          ${bulk ? html`<dt>Bulk buy</dt><dd><a href="#/bulk/${bulk.uuid}">${bulk.name}</a></dd>` : ""}
          <dt>Brand</dt><dd>${it.brand || "—"}</dd><dt>Condition</dt><dd>${it.condition || "—"}</dd>
          ${it.original_price !== null && it.original_price !== undefined ? html`<dt>List price</dt><dd>${money(it.original_price)}${it.min_price ? html` <span class="small muted">floor ${money(it.min_price)}</span>` : ""}</dd>` : ""}
          ${it.current_ebay_item_id ? html`<dt>eBay</dt><dd class="mono">${it.current_ebay_item_id}</dd>` : ""}
        </dl>
        ${it.notes ? html`<p style="white-space:pre-wrap;margin-top:10px">${it.notes}</p>` : ""}
        <div class="actions" style="margin-top:14px"><a class="btn primary" href="#/inventory/${u}/edit">Edit</a>
          ${st !== "sold" && st !== "written_off" ? html`<a class="btn" href="#/sales/new?item=${u}">Record sale</a>` : ""}
          <button class="btn" id="mv">Move…</button>
          ${st === "written_off" ? html`<button class="btn" id="restore">Back to inventory</button>` : st !== "sold" ? html`<button class="btn" id="wo">Write off</button>` : ""}
          <button class="btn danger" id="del">Delete</button></div>
      </div></div>
      <div>
        ${customDetails(it)}
        <div class="card"><h3>Sales</h3>${sales.length ? html`<div class="list">${sales.map(saleRow)}</div>` : html`<div class="muted">Not sold yet.</div>`}</div>
        ${listings.length || (st !== "sold" && st !== "written_off") ? html`<div class="card"><div class="row"><h3 style="margin:0">eBay</h3><span class="spacer"></span>
          ${st !== "sold" && st !== "written_off" && !listings.some((l) => l.status === "active") ? html`<button class="btn sm" id="linkebay">${ic("link")} Link an eBay listing</button>` : ""}</div>
          ${listings.length ? html`<div class="list">${listings.sort((a, b) => String(b.start_time || "").localeCompare(String(a.start_time || ""))).map((l) => listingRow(l, it))}</div>`
            : html`<p class="small muted" style="margin:8px 0 0">Not linked to an eBay listing.</p>`}</div>` : ""}
      </div></div>`, { back: "#/inventory" });
  $("#linkebay")?.addEventListener("click", () => linkFromItem(it));
  $("#del").addEventListener("click", async () => {
    if (!(await confirmBox("Delete this item?", "Sales and listings stay but are unlinked. This can't be undone.", { ok: "Delete", danger: true }))) return;
    await S.remove("items", u); saved("Item deleted", "#/inventory");
  });
  $("#wo")?.addEventListener("click", async () => {
    if (!(await confirmBox("Write off this item?", "Use this for items that broke, got donated or went missing. Its cost counts as a loss.", { ok: "Write off", danger: true }))) return;
    await S.save("items", u, { status: "written_off", written_off_at: M.today() }); saved("Written off", `#/inventory/${u}`);
  });
  $("#restore")?.addEventListener("click", async () => { await S.save("items", u, { status: "unlisted", written_off_at: null }); saved("Back in inventory", `#/inventory/${u}`); });
  $("#mv").addEventListener("click", async () => {
    const loc = await pickLocation(it.location_uuid);
    if (loc === undefined) return;
    await S.save("items", u, { location_uuid: loc, storage_location: loc ? S.get("locations", loc)?.name : null });
    saved(loc ? `Moved to ${S.get("locations", loc)?.name}` : "Location cleared", `#/inventory/${u}`);
  });
});

/** Returns a location uuid, null for "no location", or undefined if cancelled. */
async function pickLocation(current) {
  const rows = S.all("locations").sort((a, b) => a.name.localeCompare(b.name)).map((l) => ({ value: l.uuid, label: l.name, sub: l.code || "new", search: `${l.name} ${l.code || ""}`.toLowerCase() }));
  rows.unshift({ value: "__new", label: "+ New location…", sub: "", search: "" });
  const v = await pickBox("Choose a location", rows, { allowNone: true, empty: "No locations yet" });
  if (v === null) return undefined;
  if (v === "__none") return null;
  if (v === "__new") return newLocation();
  return v === current ? current : v;
}

async function newLocation(name = null) {
  name = name || (await promptBox("New location", { label: "Name (e.g. Shelf B3, Tote 12)", ok: "Create" }));
  if (!name) return undefined;
  const existing = S.all("locations").find((l) => l.name.toLowerCase() === name.toLowerCase());
  if (existing) return existing.uuid;
  const rec = await S.save("locations", null, { name, description: null, code: null });
  Sync.soon();
  return rec.uuid;
}

function suggestions(field) {
  return [...new Set(S.all("items").map((i) => i[field]).filter(Boolean))].sort().slice(0, 200);
}

async function itemForm(it, q) {
  const isNew = !it;
  const v = it || { quantity: 1, purchase_date: M.today(), relist_enabled: true, reprice_enabled: true, promote_enabled: true, tier_enabled: true, best_offer_enabled: true, bulk_buy_uuid: q.bulk || null, location_uuid: q.location || null };
  const locs = S.all("locations").sort((a, b) => a.name.localeCompare(b.name));
  const bulks = S.all("bulk_buys").sort((a, b) => String(b.purchase_date || "").localeCompare(String(a.purchase_date || "")));
  const photo = it ? await photoTag("items", it, "photo") : "";
  show(isNew ? "Add item" : "Edit item", html`${errBanner(it)}
    <form class="card" id="f">
      ${F.text("title", "Title *", v.title, "required autofocus")}
      <div class="fgrid">${F.text("sku", "SKU", v.sku)}${F.int("quantity", "Quantity", v.quantity)}${F.num("cost", "Total cost", v.cost, 'placeholder="what you paid"')}${F.date("purchase_date", "Purchase date", v.purchase_date)}</div>
      <div class="fgrid">${F.text("source", "Source", v.source, 'list="dl-source" placeholder="Goodwill, estate sale…"')}
        ${F.select("location_uuid", "Location", [["", "— none —"], ...locs.map((l) => [l.uuid, l.name]), ["__new", "+ New location…"]], v.location_uuid)}
        ${F.select("bulk_buy_uuid", "Bulk buy", [["", "— none —"], ...bulks.map((b) => [b.uuid, b.name])], v.bulk_buy_uuid)}</div>
      <div class="fgrid">${F.text("brand", "Brand", v.brand, 'list="dl-brand"')}${F.text("category", "Category", v.category, 'list="dl-category"')}
        ${F.select("condition", "Condition", [["", "—"], ...["New", "New with tags", "New other", "Used", "Pre-owned", "Open box", "Refurbished", "For parts or not working"].map((c) => [c, c])], v.condition)}</div>
      <div class="fgrid">${F.num("original_price", "List price", v.original_price)}${F.num("min_price", "Lowest price (repricing floor)", v.min_price)}</div>
      ${F.area("notes", "Notes", v.notes)}
      ${customInputs(it).map((c) => html`<div class="cf-section">${c}</div>`)}
      <div class="field"><label>Photo</label>${photo ? html`<div style="margin-bottom:8px">${photo}</div>` : ""}<input type="file" name="photo" accept="image/*" capture="environment"><div id="pv"></div></div>
      <details><summary class="small muted">eBay automations</summary><div style="margin-top:8px">
        ${F.check("relist_enabled", "End & relist before auto-renew", v.relist_enabled)}${F.check("reprice_enabled", "Reprice on relist", v.reprice_enabled)}${F.check("promote_enabled", "Delayed promotion", v.promote_enabled)}
        ${apiLevel() >= 2 ? html`${F.check("tier_enabled", "Store-category sale tiers", v.tier_enabled !== false)}${F.check("best_offer_enabled", "Turn on Best Offer when it ages", v.best_offer_enabled !== false)}` : ""}</div></details>
      <div class="actions"><button class="btn primary">${isNew ? "Add item" : "Save"}</button>${isNew ? html`<button class="btn" name="again" value="1">Save &amp; add another</button>` : ""}<a class="btn" href="${isNew ? "#/inventory" : `#/inventory/${it.uuid}`}">Cancel</a></div>
    </form>
    <datalist id="dl-source">${suggestions("source").map((s) => html`<option value="${s}">`)}</datalist>
    <datalist id="dl-brand">${suggestions("brand").map((s) => html`<option value="${s}">`)}</datalist>
    <datalist id="dl-category">${suggestions("category").map((s) => html`<option value="${s}">`)}</datalist>`, { back: isNew ? "#/inventory" : `#/inventory/${it.uuid}` });
  const f = $("#f");
  let photoData = null;
  f.photo.addEventListener("change", async () => {
    const file = f.photo.files[0];
    if (!file) return;
    photoData = await readImage(file);
    $("#pv").innerHTML = fmt(html`<img class="photo" style="margin-top:8px" src="data:${photoData.type};base64,${photoData.b64}">`);
  });
  f.location_uuid.addEventListener("change", async () => {
    if (f.location_uuid.value !== "__new") return;
    const uuid = await newLocation();
    if (!uuid) { f.location_uuid.value = v.location_uuid || ""; return; }
    const l = S.get("locations", uuid);
    if (![...f.location_uuid.options].some((o) => o.value === uuid)) f.location_uuid.add(new Option(l.name, uuid), f.location_uuid.options[f.location_uuid.options.length - 1]);
    f.location_uuid.value = uuid;
  });
  let again = false;
  f.addEventListener("click", (e) => { if (e.target.name === "again") again = true; });
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const d = formValues(f);
    if (!d.title) return toast("A title is required");
    try { takeCustom(d, it); } catch (err) { return toast(err.message); }
    d.location_uuid = d.location_uuid || null; d.bulk_buy_uuid = d.bulk_buy_uuid || null;
    d.storage_location = d.location_uuid ? S.get("locations", d.location_uuid)?.name : null;
    if (d.quantity === null) d.quantity = 1;
    const rec = await S.save("items", it?.uuid, d);
    if (photoData) await S.queueUpload("items", rec.uuid, "photo", photoData.name, photoData.type, photoData.b64);
    f.removeAttribute("data-dirty");
    if (again) { saved(`Added “${d.title}”`); go(`#/inventory/new?r=${Date.now()}${d.bulk_buy_uuid ? "&bulk=" + d.bulk_buy_uuid : ""}${d.location_uuid ? "&location=" + d.location_uuid : ""}`); }
    else saved(isNew ? "Item added" : "Saved", `#/inventory/${rec.uuid}`);
  });
}

// ================================================================== sales
on(/^\/sales$/, async (q) => {
  const period = q.p || (q.missing ? "all" : "90d");
  const rng = M.periodRange(period);
  const term = (q.q || "").toLowerCase();
  let rows = S.all("sales").filter((s) => M.inRange(s.sale_date, rng));
  if (term) rows = rows.filter((s) => [s.title, s.order_id, s.sku, s.marketplace, s.notes].some((v) => String(v || "").toLowerCase().includes(term)));
  if (q.missing === "cost") rows = rows.filter((s) => s.status !== "cancelled" && M.saleCalc(s).cogs === null);
  rows.sort((a, b) => String(b.sale_date).localeCompare(String(a.sale_date)));
  let gross = 0, net = 0;
  for (const s of rows) { const c = M.saleCalc(s); gross += c.gross; net += c.net; }
  show("Sales", html`
    <form class="toolbar" id="ss"><input type="search" name="q" value="${q.q || ""}" placeholder="Search title, order #…"><a class="btn primary hide-m" href="#/sales/new">+ Record sale</a></form>
    <div class="chips">${Object.entries(M.PERIODS).map(([k, l]) => html`<a class="chip ${k === period ? "on" : ""}" href="#/sales?p=${k}">${l}</a>`)}${q.missing ? html`<span class="chip on">Missing cost</span>` : ""}</div>
    <div class="card"><div class="row small muted" style="margin-bottom:6px"><span>${rows.length} sale(s)</span><span class="spacer"></span><span>${money(gross)} gross · <b class="${net < 0 ? "neg" : "pos"}">${money(net)}</b> net</span></div>
      ${rows.length ? html`<div class="list">${rows.slice(0, 400).map(saleRow)}</div>` : html`<div class="empty">No sales in this period.</div>`}</div>
    <a class="fab" href="#/sales/new" aria-label="Record sale">+</a>`);
  $("#ss").addEventListener("submit", (e) => { e.preventDefault(); go(`#/sales?p=${period}&q=${encodeURIComponent(new FormData(e.target).get("q"))}`); });
});

on(/^\/sales\/new$/, async (q) => saleForm(null, q));
on(/^\/sales\/([\w-]+)\/edit$/, async (q, u) => saleForm(S.get("sales", u), q));

on(/^\/sales\/([\w-]+)$/, async (q, u) => {
  const s = S.get("sales", u);
  if (!s) return show("Sale", html`<div class="empty">This sale isn't on this device.</div>`, { back: "#/sales" });
  const c = M.saleCalc(s), it = S.get("items", s.item_uuid);
  show(s.title || "Sale", html`${errBanner(s)}<div class="grid g2"><div class="card">
    <div class="row"><span class="pill">${s.marketplace}</span><span class="pill ${s.status === "completed" ? "ok" : "warn"}">${s.status.replace("_", " ")}</span>${pendingPill("sales", s)}</div>
    <h2 style="margin-top:8px">${s.title}</h2>
    <dl class="kv"><dt>Date</dt><dd>${M.day(s.sale_date)}</dd><dt>Order</dt><dd class="mono">${s.order_id || "—"}</dd><dt>Quantity</dt><dd>${s.quantity}</dd>
      <dt>Item</dt><dd>${it ? html`<a href="#/inventory/${it.uuid}">${it.title}</a>` : html`<span class="muted">not linked</span>`}</dd>
      ${s.buyer_city || s.buyer_state ? html`<dt>Ship to</dt><dd>${[s.buyer_city, s.buyer_state, s.buyer_country].filter(Boolean).join(", ")}</dd>` : ""}</dl>
    ${s.notes ? html`<p style="white-space:pre-wrap">${s.notes}</p>` : ""}
    <div class="actions" style="margin-top:12px"><a class="btn primary" href="#/sales/${u}/edit">Edit</a>${s.source !== "ebay_sync" ? html`<button class="btn danger" id="del">Delete</button>` : html`<span class="small muted">Synced from eBay — amounts are managed by sync.</span>`}</div></div>
    <div class="card"><h3>Profit</h3><table>
      <tr><td>Item price</td><td class="r">${money(s.sale_price)}</td></tr><tr><td>Shipping charged</td><td class="r">${money(s.shipping_charged)}</td></tr>
      <tr><td>Marketplace fees</td><td class="r">−${money(s.marketplace_fees)}</td></tr><tr><td>Ad fees</td><td class="r">−${money(s.ad_fees)}</td></tr>
      <tr><td>Shipping label</td><td class="r">−${money(s.shipping_cost)}</td></tr><tr><td>Other fees</td><td class="r">−${money(s.other_fees)}</td></tr>
      ${s.refund_amount ? html`<tr><td>Refunded</td><td class="r">−${money(s.refund_amount)}</td></tr>` : ""}
      <tr><td>Cost of goods${s.cogs_override !== null && s.cogs_override !== undefined ? " (override)" : ""}</td><td class="r">${c.cogs === null ? html`<span class="neg">missing</span>` : "−" + money(c.cogs)}</td></tr>
      <tr><th>Net profit</th><th class="r ${c.net < 0 ? "neg" : "pos"}">${money(c.net)}</th></tr>
      ${c.roi !== null ? html`<tr><td class="muted">ROI</td><td class="r muted">${c.roi}%</td></tr>` : ""}
      ${s.tax_collected ? html`<tr><td class="muted">Sales tax (remitted by marketplace)</td><td class="r muted">${money(s.tax_collected)}</td></tr>` : ""}</table></div></div>`, { back: "#/sales" });
  $("#del")?.addEventListener("click", async () => {
    if (!(await confirmBox("Delete this sale?", "The item goes back into inventory.", { ok: "Delete", danger: true }))) return;
    await S.remove("sales", u); saved("Sale deleted", "#/sales");
  });
});

async function saleForm(s, q) {
  const isNew = !s;
  const synced = s?.source === "ebay_sync";
  const item0 = S.get("items", q.item || s?.item_uuid);
  const v = s || { marketplace: (await S.getMeta("last_marketplace")) || "Facebook Marketplace", sale_date: M.today(), quantity: 1, status: "completed", item_uuid: item0?.uuid || null, title: item0?.title || "", sale_price: item0?.original_price ?? null };
  const mk = ctx.meta?.marketplaces || ["eBay", "Amazon", "Poshmark", "Mercari", "Etsy", "Facebook Marketplace", "Depop", "Whatnot", "OfferUp", "Craigslist", "In person / Offline", "Other"];
  const dis = synced ? "disabled" : "";
  show(isNew ? "Record a sale" : "Edit sale", html`${errBanner(s)}
    ${synced ? html`<div class="flash">This sale came from eBay. Amounts are kept in sync automatically; you can change the item link, cost of goods, other fees and notes.</div>` : ""}
    <form class="card" id="f">
      <div class="field"><label>Item from inventory</label><div class="row"><button type="button" class="btn" id="pick" style="flex:1;justify-content:flex-start">${item0 ? item0.title : "Choose an item…"}</button>${item0 ? html`<button type="button" class="btn" id="unpick">✕</button>` : ""}</div>
        <input type="hidden" name="item_uuid" value="${v.item_uuid || ""}"></div>
      ${F.text("title", "Title", v.title, dis)}
      <div class="fgrid">${F.select("marketplace", "Marketplace", (mk.includes(v.marketplace) ? mk : [v.marketplace, ...mk]).map((m) => [m, m]), v.marketplace, dis)}${F.date("sale_date", "Date", v.sale_date, `required ${dis}`)}${F.int("quantity", "Quantity", v.quantity, dis)}
        ${F.select("status", "Status", [["completed", "Completed"], ["partially_refunded", "Partially refunded"], ["refunded", "Refunded"], ["cancelled", "Cancelled"]], v.status, dis)}</div>
      <h3>Money in</h3><div class="fgrid">${F.num("sale_price", "Item price", v.sale_price, dis)}${F.num("shipping_charged", "Shipping charged", v.shipping_charged, dis)}${F.num("tax_collected", "Sales tax collected", v.tax_collected, dis)}</div>
      <h3>Costs</h3><div class="fgrid">${F.num("marketplace_fees", "Marketplace fees", v.marketplace_fees, dis)}${F.num("ad_fees", "Ad fees", v.ad_fees, dis)}${F.num("shipping_cost", "Shipping label", v.shipping_cost, dis)}${F.num("other_fees", "Other fees", v.other_fees)}${F.num("refund_amount", "Refunded", v.refund_amount, dis)}</div>
      <div class="fgrid">${F.num("cogs_override", "Cost of goods override", v.cogs_override, 'placeholder="uses the item cost"')}</div>
      ${F.check("restocked", "Item came back into stock (return)", v.restocked)}
      <details ${v.buyer_city ? raw("open") : ""}><summary class="small muted">Buyer location</summary><div class="fgrid" style="margin-top:8px">${F.text("buyer_city", "City", v.buyer_city, dis)}${F.text("buyer_state", "State", v.buyer_state, dis)}${F.text("buyer_country", "Country (2 letters)", v.buyer_country, `maxlength="2" ${dis}`)}</div></details>
      ${F.area("notes", "Notes", v.notes)}
      ${!synced ? F.text("order_id", "Order # (optional)", isNew ? "" : v.order_id) : ""}
      <div class="actions"><button class="btn primary">${isNew ? "Record sale" : "Save"}</button><a class="btn" href="${isNew ? "#/sales" : `#/sales/${s.uuid}`}">Cancel</a></div>
    </form>`, { back: isNew ? "#/sales" : `#/sales/${s.uuid}` });
  const f = $("#f");
  $("#pick").addEventListener("click", async () => {
    const rows = S.all("items").filter((i) => { const st = M.itemStatus(i); return st === "unlisted" || st === "listed" || i.uuid === f.item_uuid.value; })
      .sort((a, b) => a.title.localeCompare(b.title)).map((i) => ({ value: i.uuid, label: i.title, sub: [i.sku, i.storage_location, i.cost !== null && i.cost !== undefined ? money(i.cost) : "no cost"].filter(Boolean).join(" · "), search: `${i.title} ${i.sku || ""} ${i.storage_location || ""} ${i.id || ""}`.toLowerCase() }));
    const u = await pickBox("Which item sold?", rows, { empty: "No items in stock match" });
    if (!u || u === "__none") return;
    const i = S.get("items", u);
    f.item_uuid.value = u; $("#pick").textContent = i.title;
    if (!synced && !f.title.value) f.title.value = i.title;
    if (!synced && !f.sale_price.value && i.original_price) f.sale_price.value = i.original_price;
    f.setAttribute("data-dirty", "1");
  });
  $("#unpick")?.addEventListener("click", () => { f.item_uuid.value = ""; $("#pick").textContent = "Choose an item…"; });
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const d = formValues(f);
    d.item_uuid = d.item_uuid || null;
    if (!synced) {
      if (!d.sale_date) return toast("Pick a date");
      if (!d.title) d.title = S.get("items", d.item_uuid)?.title || "Sale";
      d.quantity = d.quantity || 1;
      for (const k of ["sale_price", "shipping_charged", "tax_collected", "marketplace_fees", "ad_fees", "shipping_cost", "refund_amount"]) d[k] = d[k] ?? 0;
      d.sale_date = d.sale_date.length === 10 ? `${d.sale_date}T12:00:00Z` : d.sale_date;
      if (isNew && !d.order_id) delete d.order_id;
      if (s && M.day(s.sale_date) === M.day(d.sale_date)) d.sale_date = s.sale_date; // date unchanged: keep the time
    }
    d.other_fees = d.other_fees ?? 0;
    if (isNew) { d.source = "manual"; d.line_item_id = "1"; await S.setMeta("last_marketplace", d.marketplace); }
    const rec = await S.save("sales", s?.uuid, d);
    f.removeAttribute("data-dirty");
    saved(isNew ? "Sale recorded" : "Saved", `#/sales/${rec.uuid}`);
  });
}

// ================================================================== expenses & mileage
on(/^\/expenses$/, async (q) => {
  const period = q.p || "ytd";
  const rows = S.all("expenses").filter((e) => M.inRange(e.expense_date, M.periodRange(period))).sort((a, b) => String(b.expense_date).localeCompare(String(a.expense_date)));
  const total = rows.reduce((a, e) => a + (Number(e.amount) || 0), 0);
  const byCat = {};
  for (const e of rows) byCat[e.category] = (byCat[e.category] || 0) + (Number(e.amount) || 0);
  show("Expenses", html`<div class="toolbar"><span class="spacer"></span><a class="btn primary hide-m" href="#/expenses/new">+ Add expense</a></div>
    <div class="chips">${Object.entries(M.PERIODS).map(([k, l]) => html`<a class="chip ${k === period ? "on" : ""}" href="#/expenses?p=${k}">${l}</a>`)}</div>
    <div class="grid g2"><div class="card"><div class="row small muted"><span>${rows.length} expense(s)</span><span class="spacer"></span><b>${money(total)}</b></div>
      ${rows.length ? html`<div class="list">${rows.slice(0, 400).map((e) => html`<div class="li" data-href="#/expenses/${e.uuid}"><div class="main"><div class="t">${e.description || e.vendor || e.category}</div>
        <div class="s">${M.day(e.expense_date)} · ${e.category}${e.vendor && e.description ? " · " + e.vendor : ""}${e.receipt_url ? " · 🧾" : ""}${pendingPill("expenses", e)}</div></div><div class="r">${money(e.amount)}</div></div>`)}</div>` : html`<div class="empty">No expenses in this period.</div>`}</div>
      <div class="card"><h3>By category</h3><table>${Object.entries(byCat).sort((a, b) => b[1] - a[1]).map(([c, t]) => html`<tr><td>${c}</td><td class="r">${money(t)}</td></tr>`)}</table></div></div>
    <a class="fab" href="#/expenses/new" aria-label="Add expense">+</a>`);
});

on(/^\/expenses\/(new|[\w-]+)$/, async (q, u) => {
  const e = u === "new" ? null : S.get("expenses", u);
  const v = e || { expense_date: M.today(), category: (await S.getMeta("last_category")) || "Supplies" };
  const cats = ctx.meta?.expense_categories?.map((c) => [c.name, `${c.name} (line ${c.line})`]) || [[v.category, v.category]];
  const receipt = e ? await photoTag("expenses", e, "photo") : "";
  show(e ? "Edit expense" : "Add expense", html`${errBanner(e)}<form class="card" id="f">
    <div class="fgrid">${F.date("expense_date", "Date *", v.expense_date, "required")}${F.num("amount", "Amount *", v.amount, "required")}</div>
    ${F.select("category", "Category", cats.some(([c]) => c === v.category) ? cats : [[v.category, v.category], ...cats], v.category)}
    <div class="fgrid">${F.text("vendor", "Vendor", v.vendor)}${F.text("description", "Description", v.description)}</div>
    <div class="field"><label>Receipt</label>${receipt ? html`<div style="margin-bottom:8px">${receipt}</div>` : ""}<input type="file" name="receipt" accept="image/*" capture="environment"><div id="pv"></div></div>
    <div class="actions"><button class="btn primary">Save</button><a class="btn" href="#/expenses">Cancel</a>${e ? html`<span class="spacer"></span><button type="button" class="btn danger" id="del">Delete</button>` : ""}</div></form>`, { back: "#/expenses" });
  const f = $("#f");
  let rcpt = null;
  f.receipt.addEventListener("change", async () => { const file = f.receipt.files[0]; if (!file) return; rcpt = await readImage(file, 2000); $("#pv").innerHTML = fmt(html`<img class="photo" style="margin-top:8px" src="data:${rcpt.type};base64,${rcpt.b64}">`); });
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const d = formValues(f);
    if (d.amount === null || !d.expense_date) return toast("Date and amount are required");
    const rec = await S.save("expenses", e?.uuid, d);
    if (rcpt) await S.queueUpload("expenses", rec.uuid, "receipt", rcpt.name, rcpt.type, rcpt.b64);
    await S.setMeta("last_category", d.category);
    f.removeAttribute("data-dirty");
    saved("Expense saved", "#/expenses");
  });
  $("#del")?.addEventListener("click", async () => { if (await confirmBox("Delete this expense?", "", { ok: "Delete", danger: true })) { await S.remove("expenses", e.uuid); saved("Deleted", "#/expenses"); } });
});

on(/^\/mileage$/, async (q) => {
  const period = q.p || "ytd";
  const rows = S.all("mileage").filter((m) => M.inRange(m.trip_date, M.periodRange(period))).sort((a, b) => String(b.trip_date).localeCompare(String(a.trip_date)));
  let miles = 0, ded = 0;
  for (const m of rows) { const t = (Number(m.miles) || 0) * (m.round_trip ? 2 : 1); miles += t; ded += t * M.mileageRate(ctx.meta, Number(String(m.trip_date).slice(0, 4))); }
  show("Mileage", html`<div class="toolbar"><span class="spacer"></span><a class="btn primary hide-m" href="#/mileage/new">+ Log trip</a></div>
    <div class="chips">${Object.entries(M.PERIODS).map(([k, l]) => html`<a class="chip ${k === period ? "on" : ""}" href="#/mileage?p=${k}">${l}</a>`)}</div>
    <div class="card"><div class="row small muted"><span>${rows.length} trip(s) · ${Math.round(miles * 10) / 10} miles</span><span class="spacer"></span><b>${money(ded)}</b>&nbsp;deduction</div>
      ${rows.length ? html`<div class="list">${rows.map((m) => html`<div class="li" data-href="#/mileage/${m.uuid}"><div class="main"><div class="t">${m.purpose || "Business trip"}</div>
        <div class="s">${M.day(m.trip_date)}${m.start_location || m.end_location ? ` · ${m.start_location || "?"} → ${m.end_location || "?"}` : ""}${pendingPill("mileage", m)}</div></div>
        <div class="r">${Math.round((Number(m.miles) || 0) * (m.round_trip ? 2 : 1) * 10) / 10} mi${m.round_trip ? html`<div class="small muted">round trip</div>` : ""}</div></div>`)}</div>` : html`<div class="empty">No trips logged.</div>`}</div>
    <a class="fab" href="#/mileage/new" aria-label="Log trip">+</a>`);
});

on(/^\/mileage\/(new|[\w-]+)$/, async (q, u) => {
  const m = u === "new" ? null : S.get("mileage", u);
  const last = await S.getMeta("last_trip", {});
  const v = m || { trip_date: M.today(), round_trip: true, start_location: last.start_location || "" };
  const rate = M.mileageRate(ctx.meta, new Date().getFullYear());
  show(m ? "Edit trip" : "Log a trip", html`${errBanner(m)}<form class="card" id="f">
    <div class="fgrid">${F.date("trip_date", "Date *", v.trip_date, "required")}${F.num("miles", "Miles (one way) *", v.miles, 'required step="0.1"')}</div>
    ${F.check("round_trip", "Round trip (doubles the miles)", v.round_trip)}
    ${F.text("purpose", "Purpose", v.purpose, 'placeholder="Sourcing at estate sale, post office run…"')}
    <div class="fgrid">${F.text("start_location", "From", v.start_location)}${F.text("end_location", "To", v.end_location)}</div>
    <p class="small muted">${rate ? `IRS rate this year: ${money(rate)}/mile` : ""}</p>
    <div class="actions"><button class="btn primary">Save</button><a class="btn" href="#/mileage">Cancel</a>${m ? html`<span class="spacer"></span><button type="button" class="btn danger" id="del">Delete</button>` : ""}</div></form>`, { back: "#/mileage" });
  const f = $("#f");
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const d = formValues(f);
    if (d.miles === null || !d.trip_date) return toast("Date and miles are required");
    await S.save("mileage", m?.uuid, d);
    await S.setMeta("last_trip", { start_location: d.start_location });
    f.removeAttribute("data-dirty");
    saved("Trip saved", "#/mileage");
  });
  $("#del")?.addEventListener("click", async () => { if (await confirmBox("Delete this trip?", "", { ok: "Delete", danger: true })) { await S.remove("mileage", m.uuid); saved("Deleted", "#/mileage"); } });
});

// ================================================================== locations & scanning
on(/^\/locations$/, async (q) => {
  const items = S.all("items");
  const count = {};
  for (const it of items) { const st = M.itemStatus(it); if (it.location_uuid && (st === "unlisted" || st === "listed")) count[it.location_uuid] = (count[it.location_uuid] || 0) + 1; }
  const locs = S.all("locations").sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  const canPrint = apiLevel() >= 2;
  show("Locations", html`<div class="toolbar"><a class="btn" href="#/scan">${ic("scan")} Scan</a><span class="spacer"></span>
      ${canPrint && locs.length ? html`<button class="btn" id="pr">${ic("printer")} Print labels…</button>` : ""}<button class="btn primary" id="new">${ic("plus")} New location</button></div>
    ${!canPrint ? html`<p class="small muted">Print QR labels from the web app (Locations & labels), or update your server to 1.8 to print from here.</p>` : ""}
    <div class="card" style="padding:4px 12px">${locs.length ? html`<div class="list">${locs.map((l) => html`<div class="li" data-href="#/locations/${l.uuid}"><div class="thumb">${ic("shelf")}</div><div class="main"><div class="t">${l.name}</div><div class="s">${l.code || "code assigned on sync"}${l.description ? " · " + l.description : ""}${pendingPill("locations", l)}</div></div><div class="r">${count[l.uuid] || 0} item(s)</div></div>`)}</div>` : html`<div class="empty">No locations yet.</div>`}</div>`);
  $("#new").addEventListener("click", async () => { const u = await newLocation(); if (u) go(`#/locations/${u}`); });
  $("#pr")?.addEventListener("click", () => printLabels(locs.filter((l) => l.code)));
  if (q.new) { history.replaceState(null, "", "#/locations"); const u = await newLocation(); if (u) go(`#/locations/${u}`); }
});

// print options come from the server (/meta → print); these are the 1.8 defaults
const printOpt = (k, d) => ctx.meta?.print?.[k] || d;
const LABEL_LAYOUTS = [["4x6-4", "4×6 label — 4 per label"], ["4x6-6", "4×6 label — 6 per label"], ["4x6-8", "4×6 label — 8 per label"],
  ["4x6-1", "4×6 label — 1 per label (large)"], ["4x2-1", "4″×2″ label"], ["2.25x1.25-1", "2.25″×1.25″ label"], ["2x1-1", "2″×1″ label"],
  ["letter-30", "Letter sheet — 30 per page"]];

async function printLabels(locs, preselect = null) {
  if (!locs.length) return toast("Sync first: new locations get their label code from the server");
  const v = await modal(html`<h2>Print QR labels</h2><form id="pl">
      <div class="field"><label>Layout</label><select name="layout">${printOpt("label_layouts", LABEL_LAYOUTS).map(([k, l]) => opt(k, l, k === (pref.get("labelLayout", printOpt("default_layout", "4x6-4")))))}</select></div>
      <div class="fgrid">${F.int("copies", "Copies of each", 1)}<div class="field"><label>Skip spots on first label</label><input name="skip" data-type="int" type="number" min="0" max="29" value="0"></div></div>
      <div class="row" style="margin:4px 0 6px"><b class="small">Locations</b><span class="spacer"></span><button type="button" class="btn sm" id="pa">All</button><button type="button" class="btn sm" id="pn">None</button></div>
      <div class="list" style="max-height:40vh;overflow:auto;border:1px solid var(--line);border-radius:8px;padding:2px 8px">${locs.map((l) => html`<label class="check" style="margin:6px 0"><input type="checkbox" name="loc" value="${l.uuid}" ${!preselect || preselect.includes(l.uuid) ? raw("checked") : ""}>${l.name} <span class="muted small mono">${l.code}</span></label>`)}</div>
      <div class="actions" style="justify-content:flex-end;margin-top:12px"><button type="button" class="btn" data-close="">Cancel</button><button class="btn primary">${ic("printer")} Open PDF</button></div></form>`,
  { onMount: (el, close) => {
    const f = $("#pl", el);
    $("#pa", el).addEventListener("click", () => $$("input[name=loc]", f).forEach((c) => { c.checked = true; }));
    $("#pn", el).addEventListener("click", () => $$("input[name=loc]", f).forEach((c) => { c.checked = false; }));
    f.addEventListener("submit", (e) => { e.preventDefault(); close({ layout: f.layout.value, copies: Number(f.copies.value) || 1, skip: Number(f.skip.value) || 0, locations: $$("input[name=loc]:checked", f).map((c) => c.value) }); });
  } });
  if (!v || typeof v !== "object") return;
  if (!v.locations.length) return toast("Pick at least one location");
  pref.set("labelLayout", v.layout);
  await printPdf({ kind: "labels", ...v }, "labels");
}

on(/^\/locations\/([\w-]+)$/, async (q, u) => {
  const l = S.get("locations", u);
  if (!l) return show("Location", html`<div class="empty">Location not found.</div>`, { back: "#/locations" });
  const items = S.all("items").filter((i) => i.location_uuid === u).map((it) => ({ it, st: M.itemStatus(it) }))
    .filter(({ st }) => q.all || st === "unlisted" || st === "listed").sort((a, b) => a.it.title.localeCompare(b.it.title));
  show(l.name, html`<div class="card"><div class="row"><h2 style="margin:0">${l.name}</h2>${pendingPill("locations", l)}<span class="spacer"></span><span class="mono muted">${l.code || ""}</span></div>
    ${l.description ? html`<p class="muted">${l.description}</p>` : ""}
    <div class="actions" style="margin-top:10px"><button class="btn primary" id="put">+ Put an item here</button><a class="btn" href="#/inventory/new?location=${u}">Add new item here</a><button class="btn" id="ren">Rename</button>${l.code && apiLevel() >= 2 ? html`<button class="btn" id="prl">${ic("printer")} Print label</button>` : ""}<button class="btn danger" id="del">Delete</button></div></div>
    <div class="card" style="padding:4px 12px"><div class="row" style="padding:8px 4px"><b>${items.length} item(s)</b><span class="spacer"></span><a class="small" href="#/locations/${u}${q.all ? "" : "?all=1"}">${q.all ? "Hide sold" : "Include sold"}</a></div>
      ${items.length ? html`<div class="list">${items.map(({ it, st }) => html`<div class="li" data-href="#/inventory/${it.uuid}"><div class="main"><div class="t">${it.title}</div><div class="s">${it.sku || ""} ${M.STATUS_LABEL[st]}</div></div><button class="btn sm" data-out="${it.uuid}">Remove</button></div>`)}</div>` : html`<div class="empty">Nothing here yet.</div>`}</div>`, { back: "#/locations" });
  $("#put").addEventListener("click", async () => {
    const rows = S.all("items").filter((i) => { const st = M.itemStatus(i); return (st === "unlisted" || st === "listed") && i.location_uuid !== u; })
      .sort((a, b) => a.title.localeCompare(b.title)).map((i) => ({ value: i.uuid, label: i.title, sub: [i.sku, i.storage_location ? `now: ${i.storage_location}` : "no location"].filter(Boolean).join(" · "), search: `${i.title} ${i.sku || ""} ${i.id || ""}`.toLowerCase() }));
    const iu = await pickBox(`Put an item on ${l.name}`, rows);
    if (!iu || iu === "__none") return;
    await S.save("items", iu, { location_uuid: u, storage_location: l.name });
    saved(`Moved to ${l.name}`); route();
  });
  $$("[data-out]").forEach((b) => b.addEventListener("click", async () => { await S.save("items", b.dataset.out, { location_uuid: null, storage_location: null }); saved("Removed from location"); route(); }));
  $("#prl")?.addEventListener("click", () => printLabels([l], [l.uuid]));
  $("#ren").addEventListener("click", async () => {
    const name = await promptBox("Rename location", { value: l.name, label: "Name (the QR label keeps working)" });
    if (!name || name === l.name) return;
    if (S.all("locations").some((x) => x.uuid !== u && x.name.toLowerCase() === name.toLowerCase())) return toast("Another location already has that name");
    await S.save("locations", u, { name });
    for (const it of S.all("items").filter((i) => i.location_uuid === u)) await S.putMany("items", [{ ...it, storage_location: name }]);
    saved("Renamed"); route();
  });
  $("#del").addEventListener("click", async () => {
    if (!(await confirmBox(`Delete ${l.name}?`, "Its items will have no location.", { ok: "Delete", danger: true }))) return;
    for (const it of S.all("items").filter((i) => i.location_uuid === u)) await S.save("items", it.uuid, { location_uuid: null, storage_location: null });
    await S.remove("locations", u); saved("Location deleted", "#/locations");
  });
});

let stopScan = null;
on(/^\/scan$/, async () => {
  show("Scan", html`<div class="card"><div class="scanbox" id="sb"><video playsinline muted></video><div class="frame"></div></div>
    <p class="small muted" style="text-align:center;margin:10px 0 0" id="scanmsg">Point the camera at a location label or an item's SKU barcode/QR code.</p></div>
    <form class="card row" id="man"><input name="code" placeholder="…or type a location code or SKU" style="flex:1"><button class="btn primary">Go</button></form>`);
  const handle = (text) => {
    const code = parseLocationScan(text);
    if (code) {
      const loc = S.all("locations").find((l) => (l.code || "").toUpperCase() === code);
      if (loc) return go(`#/locations/${loc.uuid}`);
    }
    const t = String(text).trim();
    const item = S.all("items").find((i) => i.sku && i.sku.toLowerCase() === t.toLowerCase()) || S.all("items").find((i) => String(i.id) === t.replace(/^#/, ""));
    if (item) return go(`#/inventory/${item.uuid}`);
    go(`#/inventory?status=all&q=${encodeURIComponent(t)}`);
  };
  $("#man").addEventListener("submit", (e) => { e.preventDefault(); const v = new FormData(e.target).get("code"); if (v) handle(v); });
  stopScan = await startScanner($("#sb video"), (text) => { stopScan?.(); handle(text); }, (msg) => { $("#scanmsg").textContent = msg; });
});
window.addEventListener("hashchange", () => { if (stopScan && location.hash !== "#/scan") { stopScan(); stopScan = null; } });

// ================================================================== shelf count sheet (server PDF)
on(/^\/count$/, async () => {
  const listed = S.all("items").filter((i) => M.itemStatus(i) === "listed");
  const instock = S.all("items").filter((i) => ["listed", "unlisted"].includes(M.itemStatus(i)));
  const locs = S.all("locations").filter((l) => l.code).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  show("Shelf count sheet", html`<div class="card"><p class="muted" style="margin-top:0">A printable sheet of what should be on your shelves: item, SKU / eBay #, location, expected quantity, and boxes to tick, write the counted quantity and notes. Grouped shelf by shelf.</p>
    ${apiLevel() < 2 ? html`<div class="flash warn">Printing from the app needs FlipDesk server 1.8 or newer. Use Inventory → Reconciliation sheet in the web app.</div>` : ""}
    <form id="cf"><div class="fgrid">
      ${F.select("scope", "What to include", printOpt("recon_scopes", [["listed", "Listed on eBay"], ["stock", "Everything in stock"], ["unlisted", "Unlisted only"]])
        .map(([k, l]) => [k, k === "listed" ? `${l} · ${listed.length}` : k === "stock" ? `${l} · ${instock.length}` : l]), "listed")}
      ${F.select("sort", "Order", printOpt("recon_sorts", [["location", "Grouped by location"], ["title", "Alphabetical by item"]]), "location")}
      ${F.select("paper", "Paper", printOpt("papers", [["letter", "Letter"], ["a4", "A4"]]), "letter")}
      ${F.select("orientation", "Orientation", [["portrait", "Portrait"], ["landscape", "Landscape"]], "portrait")}</div>
      ${locs.length ? html`<details><summary class="small muted">Only some locations…</summary><div class="list" style="max-height:34vh;overflow:auto;margin-top:6px">${locs.map((l) => html`<label class="check"><input type="checkbox" name="loc" value="${l.uuid}">${l.name}</label>`)}</div>
        ${F.check("unplaced", "Also include items with no location", true)}</details>` : ""}
      ${F.check("signature", "Add “Counted by / date” lines", true)}
      <div class="actions"><button class="btn primary" ${apiLevel() < 2 ? raw("disabled") : ""}>${ic("printer")} Open the PDF</button></div></form></div>`);
  $("#cf").addEventListener("submit", (e) => {
    e.preventDefault();
    const f = e.target;
    printPdf({ kind: "reconcile", scope: f.scope.value, sort: f.sort.value, paper: f.paper.value, orientation: f.orientation.value,
      locations: $$("input[name=loc]:checked", f).map((c) => c.value), unplaced: f.unplaced ? f.unplaced.checked : true, signature: f.signature.checked }, "count sheet");
  });
});

// ================================================================== bulk buys
on(/^\/bulk$/, async () => {
  const rows = S.all("bulk_buys").sort((a, b) => String(b.purchase_date || "").localeCompare(String(a.purchase_date || "")));
  show("Bulk buys", html`<div class="toolbar"><span class="muted small" style="align-self:center">A lot, storage unit or pallet bought as one purchase.</span><span class="spacer"></span><a class="btn primary" href="#/bulk/new">+ New bulk buy</a></div>
    <div class="card" style="padding:4px 12px">${rows.length ? html`<div class="list">${rows.map((b) => { const st = bulkStats(b); return html`<div class="li" data-href="#/bulk/${b.uuid}"><div class="main"><div class="t">${b.name}</div><div class="s">${M.day(b.purchase_date)} · ${st.items} item(s) · ${st.sold} sold${pendingPill("bulk_buys", b)}</div></div><div class="r">${money(b.total_cost)}<div class="small ${st.net - (b.total_cost || 0) < 0 ? "neg" : "pos"}">${money(st.revenueNet)} back</div></div></div>`; })}</div>` : html`<div class="empty">No bulk buys yet.</div>`}</div>`);
});

function bulkStats(b) {
  const items = S.all("items").filter((i) => i.bulk_buy_uuid === b.uuid);
  const ids = new Set(items.map((i) => i.uuid));
  let revenueNet = 0, sold = 0;
  for (const s of S.all("sales")) if (ids.has(s.item_uuid) && s.status !== "cancelled") { revenueNet += M.saleCalc(s).netBefore; sold++; }
  return { items: items.length, sold, revenueNet: Math.round(revenueNet * 100) / 100, net: revenueNet, list: items };
}

on(/^\/bulk\/(new|[\w-]+)\/edit$/, async (q, u) => bulkForm(S.get("bulk_buys", u)));
on(/^\/bulk\/new$/, async () => bulkForm(null));
on(/^\/bulk\/([\w-]+)$/, async (q, u) => {
  const b = S.get("bulk_buys", u);
  if (!b) return show("Bulk buy", html`<div class="empty">Not found.</div>`, { back: "#/bulk" });
  const st = bulkStats(b);
  const roi = b.total_cost ? Math.round(((st.revenueNet - b.total_cost) / b.total_cost) * 1000) / 10 : null;
  show(b.name, html`<div class="grid g4"><div class="card kpi"><div class="l">Paid</div><div class="v">${money(b.total_cost)}</div></div>
    <div class="card kpi"><div class="l">Back so far (after fees)</div><div class="v">${money(st.revenueNet)}</div></div>
    <div class="card kpi"><div class="l">Profit</div><div class="v ${st.revenueNet - b.total_cost < 0 ? "neg" : "pos"}">${money(st.revenueNet - (b.total_cost || 0))}</div><div class="small muted">${roi !== null ? `${roi}% ROI` : ""}</div></div>
    <div class="card kpi"><div class="l">Items</div><div class="v">${st.items}</div><div class="small muted">${st.sold} sold</div></div></div>
    <div class="card"><div class="row"><div><b>${b.source || ""}</b> <span class="muted">${M.day(b.purchase_date)}</span></div><span class="spacer"></span><a class="btn sm" href="#/inventory/new?bulk=${u}">+ Add item</a><a class="btn sm" href="#/bulk/${u}/edit">Edit</a></div>
      ${b.notes ? html`<p style="white-space:pre-wrap">${b.notes}</p>` : ""}
      <p class="small muted">Split the cost across items from the web app (Bulk buys → Allocate).</p>
      <div class="list">${st.list.map((it) => html`<div class="li" data-href="#/inventory/${it.uuid}"><div class="main"><div class="t">${it.title}</div><div class="s">${M.STATUS_LABEL[M.itemStatus(it)]}</div></div><div class="r">${money(it.cost)}</div></div>`)}</div></div>`, { back: "#/bulk" });
});

async function bulkForm(b) {
  const v = b || { purchase_date: M.today() };
  show(b ? "Edit bulk buy" : "New bulk buy", html`${errBanner(b)}<form class="card" id="f">${F.text("name", "Name *", v.name, 'required placeholder="Storage unit #14"')}
    <div class="fgrid">${F.date("purchase_date", "Date", v.purchase_date)}${F.num("total_cost", "Total cost", v.total_cost)}${F.text("source", "Source", v.source)}</div>${F.area("notes", "Notes", v.notes)}
    <div class="actions"><button class="btn primary">Save</button><a class="btn" href="${b ? `#/bulk/${b.uuid}` : "#/bulk"}">Cancel</a>${b ? html`<span class="spacer"></span><button type="button" class="btn danger" id="del">Delete</button>` : ""}</div></form>`, { back: "#/bulk" });
  const f = $("#f");
  f.addEventListener("submit", async (e) => { e.preventDefault(); const d = formValues(f); if (!d.name) return; d.total_cost = d.total_cost ?? 0; const rec = await S.save("bulk_buys", b?.uuid, d); f.removeAttribute("data-dirty"); saved("Saved", `#/bulk/${rec.uuid}`); });
  $("#del")?.addEventListener("click", async () => {
    if (!(await confirmBox("Delete this bulk buy?", "Its items are kept.", { ok: "Delete", danger: true }))) return;
    for (const it of S.all("items").filter((i) => i.bulk_buy_uuid === b.uuid)) await S.save("items", it.uuid, { bulk_buy_uuid: null });
    await S.remove("bulk_buys", b.uuid); saved("Deleted", "#/bulk");
  });
}

// ================================================================== listings & alerts (server data)
on(/^\/listings$/, async (q) => {
  const term = (q.q || "").toLowerCase();
  const tab = q.s || "active";
  let rows = S.all("listings").filter((l) => tab === "all" || (tab === "unlinked" ? l.status === "active" && !l.item_uuid : l.status === tab));
  if (term) rows = rows.filter((l) => [l.title, l.sku, l.ebay_item_id].some((v) => String(v || "").toLowerCase().includes(term)));
  rows.sort((a, b) => String(b.start_time || "").localeCompare(String(a.start_time || "")));
  const unlinked = S.all("listings").filter((l) => l.status === "active" && !l.item_uuid).length;
  show("eBay listings", html`<form class="toolbar" id="ls"><input type="search" name="q" value="${q.q || ""}" placeholder="Search title, SKU, item #…"></form>
    <div class="chips">${[["active", "Active"], ["unlinked", `Not linked ${unlinked}`], ["ended", "Ended"], ["sold", "Sold"], ["all", "All"]].map(([k, l]) => html`<a class="chip ${tab === k ? "on" : ""}" href="#/listings?s=${k}">${l}</a>`)}</div>
    <div class="card" style="padding:4px 12px">${rows.length ? html`<div class="list">${rows.slice(0, 400).map((l) => listingRow(l, l.item_uuid ? S.get("items", l.item_uuid) : null))}</div>` : html`<div class="empty">No listings here. They sync from eBay through your server.</div>`}</div>`);
  $("#ls").addEventListener("submit", (e) => { e.preventDefault(); go(`#/listings?s=${tab}&q=${encodeURIComponent(new FormData(e.target).get("q"))}`); });
});

on(/^\/listings\/(\w+)$/, async (q, id) => {
  const l = S.all("listings").find((x) => x.ebay_item_id === id);
  if (!l) return show("eBay listing", html`<div class="empty">That listing isn't on this device.</div>`, { back: "#/listings" });
  const it = l.item_uuid ? S.get("items", l.item_uuid) : null;
  const t = tierInfo(l, it), b = bestOfferInfo(l, it);
  const active = l.status === "active";
  show(l.title || id, html`<div class="grid g2"><div class="card">
      ${l.image_url ? html`<img class="photo" src="${l.image_url}" referrerpolicy="no-referrer" alt="" style="margin-bottom:12px">` : ""}
      <div class="row"><span class="pill ${active ? "info" : ""}">${l.status}</span>${l.promoted ? html`<span class="pill warn">promoted</span>` : ""}</div>
      <h2 style="margin-top:8px">${l.title}</h2>
      <dl class="kv"><dt>Item #</dt><dd class="mono">${id}</dd><dt>Price</dt><dd>${money(l.price)}</dd><dt>Quantity</dt><dd>${(l.quantity || 1) - (l.quantity_sold || 0)} left</dd>
        <dt>Watching</dt><dd>${l.watch_count || 0}</dd>${l.sku ? html`<dt>SKU</dt><dd class="mono">${l.sku}</dd>` : ""}
        <dt>Listed</dt><dd>${M.day(l.start_time)}</dd>${l.duration === "GTC" && l.end_time ? html`<dt>Renews</dt><dd>${M.day(l.end_time)}</dd>` : ""}
        ${l.store_cat_id || l.store_cat2_id ? html`<dt>Store categories</dt><dd>${[storeCatName(l.store_cat_id), storeCatName(l.store_cat2_id)].filter(Boolean).join(" · ")}</dd>` : ""}
        ${t ? html`<dt>Sale tier</dt><dd>${t.cur}${t.next ? html`<div class="small muted">Moves to ${t.next} ${t.left <= 0 ? (t.atRelist ? "at the next relist" : "on the next run") : `in ${t.left} day(s)`}</div>` : html`<div class="small muted">Top tier</div>`}</dd>` : ""}
        <dt>Best Offer</dt><dd>${l.best_offer ? "On" : b ? (b.left > 0 ? `Turns on in ${b.left} day(s)` : "Turns on at the next run") : l.best_offer === false ? "Off" : "—"}</dd>
        ${l.previous_ebay_item_id ? html`<dt>Relisted from</dt><dd class="mono">${l.previous_ebay_item_id}</dd>` : ""}</dl>
      <div class="actions" style="margin-top:14px">${l.url || id ? html`<a class="btn" href="#" data-external="${l.url || `https://www.ebay.com/itm/${id}`}">${ic("tag")} Open on eBay</a>` : ""}</div></div>
    <div class="card"><h3>Inventory item</h3>
      ${it ? html`<div class="list"><div class="li" data-href="#/inventory/${it.uuid}"><div class="main"><div class="t">${it.title}</div>
        <div class="s">${[it.id ? `#${it.id}` : "", it.storage_location ? `📍 ${it.storage_location}` : "", it.cost !== null && it.cost !== undefined ? `cost ${money(it.cost)}` : "no cost yet"].filter(Boolean).join(" · ")}</div></div></div></div>`
        : html`<p class="muted">Not linked. Link it to the item you logged when you bought it, so its cost and shelf are known.</p>`}
      ${active ? html`<div class="actions" style="margin-top:10px"><button class="btn ${it ? "" : "primary"}" id="lnk">${ic("link")} ${it ? "Link to a different item" : "Link to inventory"}</button></div>
        <p class="small muted">If FlipDesk created a bare item for this listing, it's merged into the one you pick. Needs a connection.</p>` : ""}</div></div>`, { back: "#/listings" });
  $("#lnk")?.addEventListener("click", () => linkFromListing(l));
});

on(/^\/notifications$/, async () => {
  show("Alerts", html`<div class="card" id="nl"><div class="empty">Loading…</div></div>`);
  try {
    const api = await Sync.client();
    const d = await api.get("/api/v1/notifications?limit=100");
    $("#nl").innerHTML = fmt(html`<div class="row" style="margin-bottom:6px"><b>${d.unread} unread</b><span class="spacer"></span>${d.unread ? html`<button class="btn sm" id="ra">Mark all read</button>` : ""}</div>
      ${d.items.length ? html`<div class="list">${d.items.map((n) => html`<div class="li"><div class="main"><div class="t">${n.read ? "" : "● "}${n.title}</div><div class="s">${M.day(n.ts)} · ${n.kind}${n.body ? " · " + n.body : ""}</div></div></div>`)}</div>` : html`<div class="empty">No alerts.</div>`}`);
    $("#ra")?.addEventListener("click", async () => { await api.post("/api/v1/notifications/read-all", {}); route(); });
  } catch (e) {
    $("#nl").innerHTML = fmt(html`<div class="empty">${e.kind === "offline" ? "Alerts need a connection to your server." : e.message}</div>`);
  }
});

// ================================================================== more (mobile) & settings
on(/^\/more$/, async () => {
  const tiles = (rows) => html`<div class="tiles">${rows.map(([h, i, l]) => html`<a class="tile" href="${h}">${ic(i)}<span>${l}</span></a>`)}</div>`;
  show("More", html`<button class="side-search block-search" data-palette>${ic("search")}<span>Search everything…</span></button>
    ${NAV_GROUPS.filter(([g]) => g).map(([g, rows]) => html`<h3 style="margin:18px 4px 8px">${g}</h3>${tiles(rows.filter(([h]) => !["#/inventory", "#/sales", "#/scan"].includes(h)))}`)}
    ${ctx.server ? html`<h3 style="margin:18px 4px 8px">Server</h3><div class="tiles"><a class="tile" href="#" id="web2">${ic("cloud")}<span>Open web app</span></a></div>
      <p class="small muted" style="margin:8px 4px">Automations (relist, sale tiers, Best Offer), reports and eBay settings are in the web app.</p>` : ""}`);
  $("#web2")?.addEventListener("click", (e) => { e.preventDefault(); host.openExternal(ctx.server); });
});

on(/^\/settings$/, async () => {
  const pending = [];
  for (const e of S.ENTITIES) for (const r of S.all(e, { includeDeleted: true })) if (S.isDirty(e, r)) pending.push({ e, r });
  const log = await S.recentLog(40);
  const st = Sync.status;
  const counts = Object.fromEntries(S.ENTITIES.map((e) => [e, S.all(e).length]));
  show("Settings", html`<div class="grid g2"><div>
    <div class="card"><h2>Sync</h2><dl class="kv"><dt>Server</dt><dd class="mono">${ctx.server}</dd><dt>Signed in as</dt><dd>${ctx.user?.display_name || ctx.user?.username || "—"}${ctx.user?.is_admin ? " (admin)" : ""}</dd>
      <dt>Last sync</dt><dd>${st.lastSync ? new Date(st.lastSync).toLocaleString() : "never"}</dd><dt>Waiting to send</dt><dd>${pending.length} change(s)</dd>
      <dt>On this device</dt><dd>${counts.items} items · ${counts.sales} sales · ${counts.expenses} expenses · ${counts.mileage} trips</dd></dl>
      ${st.lastError ? html`<div class="flash err" style="margin-top:10px">${st.lastError}</div>` : ""}
      <div class="actions" style="margin-top:12px"><button class="btn primary" id="sync">Sync now</button><button class="btn" id="full">Re-download everything</button>${ctx.user?.is_admin ? html`<button class="btn" id="ebay">Sync eBay now</button>` : ""}</div></div>
    ${pending.length ? html`<div class="card"><h2>Waiting to sync</h2><div class="list">${pending.slice(0, 100).map(({ e, r }) => html`<div class="li"><div class="main"><div class="t">${Sync.label(e, r)}</div>
      <div class="s">${r._del ? "delete" : r._base ? "edit: " + Object.keys(S.diff(e, r)).join(", ") : "new"}${r._err ? html` · <span class="neg">${r._err}</span>` : ""}</div></div>
      <button class="btn sm" data-discard="${e}:${r.uuid}">Discard</button></div>`)}</div></div>` : ""}
    <div class="card"><h2>This device</h2><dl class="kv"><dt>App</dt><dd>FlipDesk ${ctx.info.platform === "android" ? "for Android" : ctx.info.platform === "windows" ? "for Windows" : ""} ${ctx.info.app_version || APP_VERSION}</dd><dt>Server version</dt><dd>${ctx.meta?.server?.version || "—"}</dd></dl>
      <div class="actions" style="margin-top:12px"><button class="btn" id="web">Open the web app</button><button class="btn danger" id="out">Disconnect…</button></div></div>
  </div><div><div class="card"><h2>Sync log</h2>${log.length ? html`<table>${log.map((l) => html`<tr><td class="small muted nowrap">${new Date(l.ts).toLocaleString()}</td><td class="small ${l.kind === "error" ? "neg" : ""}">${l.message}</td></tr>`)}</table>` : html`<div class="muted">Nothing to report.</div>`}</div></div></div>`);
  $("#sync").addEventListener("click", async () => { await Sync.syncNow(); toast(Sync.status.lastError || "Up to date"); route(); });
  $("#full").addEventListener("click", async () => { await Sync.syncNow({ full: true }); toast(Sync.status.lastError || "Downloaded a fresh copy"); route(); });
  $("#ebay")?.addEventListener("click", async () => { try { await (await Sync.client()).post("/api/v1/actions/sync-ebay", {}); toast("eBay sync started on the server"); } catch (e) { toast(e.message); } });
  $("#web").addEventListener("click", () => host.openExternal(ctx.server));
  $$("[data-discard]").forEach((b) => b.addEventListener("click", async () => {
    const [e, u] = b.dataset.discard.split(":");
    const r = S.getRaw(e, u);
    if (!(await confirmBox("Discard this change?", r._base ? "The record goes back to the server's copy." : "This record was never synced and will be removed.", { ok: "Discard", danger: true }))) return;
    if (r._base) await S.putMany(e, [{ ...r._base, _base: { ...r._base }, _rev: (r._rev || 0) + 1 }]); else await S.removeMany(e, [u]);
    Sync.refreshStatus(); route();
  }));
  $("#out").addEventListener("click", async () => {
    const n = S.pendingCount();
    if (!(await confirmBox("Disconnect this device?", n ? `${n} change(s) haven't synced and will be lost. All data is removed from this device.` : "All FlipDesk data is removed from this device. Your server keeps everything.", { ok: "Disconnect", danger: true }))) return;
    try { await (await Sync.client()).post("/api/v1/auth/logout", {}); } catch { /* offline is fine */ }
    await S.wipe(); ctx.user = null; ctx.server = ""; location.hash = "#/connect"; route();
  });
});

// ================================================================== connect / pairing
async function pageConnect(q) {
  drawChrome("Connect", { bare: true });
  const reauth = !!q.reauth || !!(await S.getMeta("needs_signin"));
  const server = q.server || ctx.server || (await S.getMeta("last_server", ""));
  $("#side").innerHTML = ""; $("#tabs").innerHTML = "";
  $("#view").innerHTML = fmt(html`<div class="connect">
    <div class="logo"><img src="icons/icon.svg" alt=""><div><h1>FlipDesk</h1><div class="muted small">Connect to your FlipDesk server</div></div></div>
    ${reauth ? html`<div class="flash warn">Sign in again to resume syncing. Changes saved on this device are kept.</div>` : ""}
    <form class="card" id="s1"><div class="field"><label>Server address</label><input name="server" type="text" inputmode="url" autocapitalize="none" spellcheck="false" value="${server}" placeholder="https://flip.example.com or 192.168.1.20:8080" required autocomplete="url"></div>
      <div class="help">The same address you open FlipDesk at in a browser — works with the Windows server and the Docker container.</div>
      <div class="actions"><button class="btn primary">Continue</button></div></form>
    <div id="s2"></div></div>`);
  wire();
  $("#s1").addEventListener("submit", async (e) => {
    e.preventDefault();
    const url = normalizeServer(new FormData(e.target).get("server"));
    await checkServer(url, q.code || "");
  });
  if (q.server) await checkServer(normalizeServer(q.server), q.code || "");
}

async function checkServer(url, code = "") {
  const box = $("#s2");
  box.innerHTML = fmt(html`<div class="card muted">Checking ${url}…</div>`);
  const api = new Api(url, "");
  let info;
  try {
    info = await api.get("/api/v1/server", { auth: false });
    if (info.app !== "FlipDesk" || !info.api) throw new ApiError("http", "That address isn't a FlipDesk server.");
  } catch (e) {
    if (e.kind === "cert") return certPrompt(url, e, () => checkServer(url, code));
    const hint = e.status === 404 ? "This server is running an older FlipDesk. Update it to 1.7 or newer to use the apps." : e.kind === "offline" ? "Can't reach it. Check the address, and that this device is on the same network or the server is reachable from the internet." : e.message;
    box.innerHTML = fmt(html`<div class="flash err">${hint}</div>`);
    return;
  }
  await S.setMeta("last_server", url);
  const pw = info.auth.password;
  box.innerHTML = fmt(html`<div class="card"><div class="row"><span class="pill ok">FlipDesk ${info.version}</span><span class="small muted">${url}</span></div>
    <h2 style="margin-top:12px">Use a pairing code</h2><p class="small muted">On the web app open <b>My account → Apps &amp; devices → Connect an app</b>. Works with passkeys and single sign-on.</p>
    <form id="pair" class="row"><input name="code" class="code-input" placeholder="XXXX-XXXX" maxlength="9" autocomplete="one-time-code" value="${code}" style="flex:1" required><button class="btn primary">Pair</button></form>
    ${host.platform === "android" ? html`<button class="btn block" id="scanpair" style="margin-top:8px">📷 Scan the QR code instead</button>` : ""}
    ${pw ? html`<h2 style="margin-top:22px">…or sign in</h2><form id="login">${F.text("username", "Username", "", 'autocomplete="username" autocapitalize="none" required')}
      <div class="field"><label>Password</label><input name="password" type="password" autocomplete="current-password" required></div>
      <div class="field" id="mfa" hidden><label>Authenticator or recovery code</label><input name="code" inputmode="numeric" autocomplete="one-time-code"></div>
      <button class="btn primary">Sign in</button></form>` : ""}
    <div id="cerr"></div></div>`);
  const finish = async (resp) => {
    const prev = await S.getMeta("server", "");
    if (prev && prev !== url) await S.wipe(); // different server: start clean
    await S.setMetaMany({ server: url, token: resp.token, user: resp.user, device: resp.device, needs_signin: false });
    if (!prev || prev !== url) await S.setMetaMany({ epoch: "", cursor: 0 });
    ctx.server = url; ctx.user = resp.user;
    Sync.status.needsSignIn = false;
    box.innerHTML = fmt(html`<div class="card"><b>Connected.</b> Downloading your data…</div>`);
    await Sync.syncNow({ full: !prev || prev !== url });
    Sync.startAuto();
    location.hash = "#/"; route();
  };
  const body = () => ({ device_name: ctx.info.device_name || (host.platform === "android" ? "Android" : host.platform === "windows" ? "Windows PC" : "Browser"), platform: host.platform, app_version: ctx.info.app_version || APP_VERSION });
  const fail = (e) => { $("#cerr").innerHTML = fmt(html`<div class="flash err" style="margin-top:10px">${e.message}</div>`); };
  $("#pair").addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await finish(await api.post("/api/v1/auth/pair", { ...body(), code: new FormData(e.target).get("code") }, { auth: false })); } catch (err) { fail(err); }
  });
  $("#scanpair")?.addEventListener("click", () => scanPairing());
  $("#login")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const d = Object.fromEntries(new FormData(e.target));
    try {
      const r = await api.post("/api/v1/auth/login", { ...body(), username: d.username, password: d.password, code: d.code || undefined }, { auth: false });
      if (r.mfa_required) { $("#mfa").hidden = false; $("#mfa input").focus(); fail({ message: "Enter the code from your authenticator app (or a recovery code)." }); return; }
      await finish(r);
    } catch (err) { fail(err); }
  });
  if (code) $("#pair").requestSubmit();
}

async function certPrompt(url, e, retry) {
  $("#s2").innerHTML = fmt(html`<div class="card"><div class="flash warn">This server uses a certificate your device doesn't trust (for example a self-signed one).</div>
    <p class="small">Only continue if this is your own server. Fingerprint (SHA-256):</p><p class="mono small" style="word-break:break-all">${e.fingerprint}</p>
    <div class="actions"><button class="btn primary" id="trust">Trust this server</button></div></div>`);
  $("#trust").addEventListener("click", async () => { await host.trust(e.host, e.fingerprint); retry(); });
}

async function scanPairing() {
  const close = await modal(html`<h2>Scan the pairing QR code</h2><div class="scanbox"><video playsinline muted></video><div class="frame"></div></div><p class="small muted" id="pm">Account → Apps &amp; devices on the web app.</p><div class="actions" style="justify-content:flex-end"><button class="btn" data-close="">Cancel</button></div>`,
    { onMount: async (el, done) => {
      const stop = await startScanner($("video", el), (text) => { stop(); done(null); handleDeepLink(text); }, (m) => { $("#pm", el).textContent = m; });
      el.closest(".modal-bg").addEventListener("click", () => stop(), { once: true });
    } });
  return close;
}

function handleDeepLink(url) {
  try {
    const u = new URL(String(url).replace(/^flipdesk:\/\//, "https://flipdesk.invalid/"));
    if (!u.pathname.includes("pair")) return;
    const server = u.searchParams.get("server"), code = u.searchParams.get("code");
    if (server && code) { location.hash = `#/connect?server=${encodeURIComponent(server)}&code=${encodeURIComponent(code)}`; }
  } catch { toast("That QR code isn't a FlipDesk pairing code"); }
}

on(/^\/connect$/, async (q) => pageConnect(q));

boot().catch((e) => { console.error(e); document.getElementById("view").innerHTML = `<div class="flash err" style="margin:20px">FlipDesk couldn't start: ${esc(e.message || e)}</div>`; });
