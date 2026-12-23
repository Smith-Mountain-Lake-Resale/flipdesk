// Local database (IndexedDB). Every replicated record is stored as the
// server's fields plus bookkeeping:
//   _base   the last server copy (null = created here, not yet on the server)
//   _rev    bumps on every local edit (lets sync notice edits made mid-push)
//   _del    deleted here, waiting to push
//   _err    the server refused the last push of this record (shown in the UI)
// Pending changes are simply "fields where the record differs from _base", so
// many offline edits to one record collapse into a single update.

export const ENTITIES = ["locations", "bulk_buys", "items", "listings", "sales", "expenses", "mileage"];
export const WRITABLE = {
  locations: ["name", "description"],
  bulk_buys: ["name", "purchase_date", "total_cost", "source", "notes"],
  items: ["sku", "title", "quantity", "cost", "source", "purchase_date", "location_uuid", "category", "brand",
    "condition", "notes", "bulk_buy_uuid", "original_price", "min_price", "relist_enabled", "reprice_enabled",
    "promote_enabled", "tier_enabled", "best_offer_enabled", "status", "custom"],
  listings: [],
  sales: ["marketplace", "order_id", "sale_date", "quantity", "sale_price", "shipping_charged", "tax_collected",
    "marketplace_fees", "ad_fees", "shipping_cost", "refund_amount", "status", "buyer_city", "buyer_state",
    "buyer_country", "title", "other_fees", "cogs_override", "restocked", "notes", "item_uuid"],
  expenses: ["expense_date", "category", "description", "vendor", "amount", "item_uuid", "bulk_buy_uuid"],
  mileage: ["trip_date", "miles", "purpose", "start_location", "end_location", "round_trip"],
};

const DB_NAME = "flipdesk";
const DB_VERSION = 1;
let _db = null;

function req(r) {
  return new Promise((res, rej) => { r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
}

function done(tx) {
  return new Promise((res, rej) => { tx.oncomplete = () => res(); tx.onerror = () => rej(tx.error); tx.onabort = () => rej(tx.error); });
}

export async function open() {
  if (_db) return _db;
  _db = await new Promise((res, rej) => {
    const r = indexedDB.open(DB_NAME, DB_VERSION);
    r.onupgradeneeded = () => {
      const db = r.result;
      for (const e of ENTITIES) if (!db.objectStoreNames.contains(e)) db.createObjectStore(e, { keyPath: "uuid" });
      if (!db.objectStoreNames.contains("meta")) db.createObjectStore("meta");
      if (!db.objectStoreNames.contains("uploads")) db.createObjectStore("uploads", { keyPath: "key" });
      if (!db.objectStoreNames.contains("files")) db.createObjectStore("files");
      if (!db.objectStoreNames.contains("log")) db.createObjectStore("log", { keyPath: "id", autoIncrement: true });
    };
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
    r.onblocked = () => rej(new Error("Close other FlipDesk windows and try again."));
  });
  return _db;
}

// ------------------------------------------------------------------ meta (key/value)
export async function getMeta(key, dflt = null) {
  const db = await open();
  const v = await req(db.transaction("meta").objectStore("meta").get(key));
  return v === undefined ? dflt : v;
}

export async function setMeta(key, value) {
  const db = await open();
  const tx = db.transaction("meta", "readwrite");
  tx.objectStore("meta").put(value, key);
  await done(tx);
}

export async function setMetaMany(obj) {
  const db = await open();
  const tx = db.transaction("meta", "readwrite");
  for (const [k, v] of Object.entries(obj)) tx.objectStore("meta").put(v, k);
  await done(tx);
}

// ------------------------------------------------------------------ records
const cache = new Map(); // entity -> Map(uuid -> record); the app reads from memory

export async function loadAll() {
  const db = await open();
  for (const e of ENTITIES) {
    const rows = await req(db.transaction(e).objectStore(e).getAll());
    cache.set(e, new Map(rows.map((r) => [r.uuid, r])));
  }
}

export function all(entity, { includeDeleted = false } = {}) {
  const m = cache.get(entity) || new Map();
  const out = [];
  for (const r of m.values()) if (includeDeleted || !r._del) out.push(r);
  return out;
}

export function get(entity, uuid) {
  if (!uuid) return null;
  const r = cache.get(entity)?.get(uuid);
  return r && !r._del ? r : null;
}

export function getRaw(entity, uuid) {
  return cache.get(entity)?.get(uuid) || null;
}

/** Write records (already in stored shape) and optional meta in one transaction. */
export async function putMany(entity, records, meta = null) {
  const db = await open();
  const stores = meta ? [entity, "meta"] : [entity];
  const tx = db.transaction(stores, "readwrite");
  const os = tx.objectStore(entity);
  const m = cache.get(entity) || new Map();
  for (const r of records) { os.put(r); m.set(r.uuid, r); }
  if (meta) for (const [k, v] of Object.entries(meta)) tx.objectStore("meta").put(v, k);
  cache.set(entity, m);
  await done(tx);
}

export async function removeMany(entity, uuids) {
  const db = await open();
  const tx = db.transaction(entity, "readwrite");
  const os = tx.objectStore(entity);
  const m = cache.get(entity) || new Map();
  for (const u of uuids) { os.delete(u); m.delete(u); }
  await done(tx);
}

export function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

/** Local edit: merge `changes` into a record (creating it if needed). */
export async function save(entity, uuidOrNull, changes) {
  const u = uuidOrNull || uuid();
  const cur = getRaw(entity, u);
  const now = new Date().toISOString();
  const rec = cur ? { ...cur } : { uuid: u, version: 0, _base: null, created_at: now.slice(0, 19) + "Z" };
  for (const [k, v] of Object.entries(changes)) rec[k] = v;
  rec._rev = (rec._rev || 0) + 1;
  rec._mtime = now;
  delete rec._err;
  await putMany(entity, [rec]);
  return rec;
}

export async function remove(entity, uuid_) {
  const cur = getRaw(entity, uuid_);
  if (!cur) return;
  if (!cur._base) { // never reached the server: just forget it
    await removeMany(entity, [uuid_]);
    await dropUploadsFor(entity, uuid_);
    return;
  }
  await putMany(entity, [{ ...cur, _del: true, _rev: (cur._rev || 0) + 1, _mtime: new Date().toISOString() }]);
}

const isObj = (x) => x !== null && typeof x === "object" && !Array.isArray(x);
const emptyish = (x) => x === null || x === undefined || x === "" || (isObj(x) && !Object.keys(x).length);

function same(a, b) {
  if (emptyish(a) && emptyish(b)) return true;
  if (isObj(a) || isObj(b)) {   // plugin field values ("custom"): compare key by key
    if (!isObj(a) || !isObj(b)) return false;
    const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
    for (const k of keys) if (!same(a[k], b[k])) return false;
    return true;
  }
  if (typeof a === "number" || typeof b === "number") {
    const x = Number(a), y = Number(b);
    if (!Number.isNaN(x) && !Number.isNaN(y)) return Math.abs(x - y) < 0.00005;
  }
  return a === b;
}
export { same };

/** Fields that differ from the last server copy: {name: [old, new]}. */
export function diff(entity, rec) {
  const out = {};
  const base = rec._base || {};
  for (const f of WRITABLE[entity] || []) {
    if (!(f in rec)) continue;
    if (!rec._base || !same(base[f], rec[f])) out[f] = [rec._base ? (base[f] ?? null) : null, rec[f] ?? null];
  }
  return out;
}

export function isDirty(entity, rec) {
  if (rec._del) return !!rec._base;
  if (!rec._base) return true;
  return Object.keys(diff(entity, rec)).length > 0;
}

export function pendingCount() {
  let n = 0;
  for (const e of ENTITIES) for (const r of all(e, { includeDeleted: true })) if (isDirty(e, r)) n++;
  return n;
}

// ------------------------------------------------------------------ uploads (photos/receipts taken offline)
export async function queueUpload(entity, uuid_, kind, name, type, b64) {
  const db = await open();
  const tx = db.transaction("uploads", "readwrite");
  tx.objectStore("uploads").put({ key: `${entity}:${uuid_}:${kind}`, entity, uuid: uuid_, kind, name, type, b64, ts: Date.now() });
  await done(tx);
}

export async function uploads() {
  const db = await open();
  return req(db.transaction("uploads").objectStore("uploads").getAll());
}

export async function dropUpload(key) {
  const db = await open();
  const tx = db.transaction("uploads", "readwrite");
  tx.objectStore("uploads").delete(key);
  await done(tx);
}

async function dropUploadsFor(entity, uuid_) {
  for (const u of await uploads()) if (u.entity === entity && u.uuid === uuid_) await dropUpload(u.key);
}

export async function pendingUpload(entity, uuid_, kind) {
  const db = await open();
  return (await req(db.transaction("uploads").objectStore("uploads").get(`${entity}:${uuid_}:${kind}`))) || null;
}

// ------------------------------------------------------------------ file cache (photos viewed online)
export async function getFile(url) {
  const db = await open();
  return (await req(db.transaction("files").objectStore("files").get(url))) || null;
}

export async function putFile(url, dataUrl) {
  const db = await open();
  const tx = db.transaction("files", "readwrite");
  tx.objectStore("files").put(dataUrl, url);
  await done(tx);
}

// ------------------------------------------------------------------ sync log (shown in Settings)
export async function log(kind, message) {
  const db = await open();
  const tx = db.transaction("log", "readwrite");
  tx.objectStore("log").add({ ts: new Date().toISOString(), kind, message });
  await done(tx);
}

export async function recentLog(limit = 50) {
  const db = await open();
  const rows = await req(db.transaction("log").objectStore("log").getAll());
  if (rows.length > 500) { // trim
    const tx = db.transaction("log", "readwrite");
    for (const r of rows.slice(0, rows.length - 300)) tx.objectStore("log").delete(r.id);
    await done(tx);
  }
  return rows.slice(-limit).reverse();
}

/** Forget everything (sign out / switch server). */
export async function wipe() {
  const db = await open();
  const names = [...ENTITIES, "meta", "uploads", "files", "log"];
  const tx = db.transaction(names, "readwrite");
  for (const n of names) tx.objectStore(n).clear();
  await done(tx);
  cache.clear();
}
