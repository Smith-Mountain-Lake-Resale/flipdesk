// Offline sync: push local changes (three-way merged on the server), then
// pull the server's change feed. A full snapshot is used for the first sync,
// after a server restore (new epoch) or when the feed was compacted past us.
import * as S from "./store.js";
import { Api, ApiError } from "./api.js";

const PUSH_ORDER = ["locations", "bulk_buys", "items", "sales", "expenses", "mileage"];
const BATCH = 200;

export const status = {
  running: false,
  phase: "",
  lastSync: null,
  lastError: null,
  online: null,
  pending: 0,
  needsSignIn: false,
};
const listeners = new Set();
export function onStatus(fn) { listeners.add(fn); return () => listeners.delete(fn); }
function emit(patch = {}) {
  Object.assign(status, patch, { pending: S.pendingCount() });
  for (const fn of listeners) { try { fn(status); } catch (e) { console.error(e); } }
}
const dataListeners = new Set();
export function onData(fn) { dataListeners.add(fn); return () => dataListeners.delete(fn); }
function dataChanged() { for (const fn of dataListeners) { try { fn(); } catch (e) { console.error(e); } } }

export async function client() {
  return new Api(await S.getMeta("server", ""), await S.getMeta("token", ""));
}

// ------------------------------------------------------------------ record shapes
function stored(server, cur = null) {
  return { ...server, _base: { ...server }, _rev: cur?._rev || 0, _mtime: cur?._mtime };
}

/** Merge a fresh server copy into a record that still has unsynced local edits. */
function rebase(entity, cur, server) {
  if (!cur || !S.isDirty(entity, cur)) return stored(server, cur);
  if (cur._del) return { ...cur, _base: { ...server } };
  const d = S.diff(entity, cur);
  const base = { ...server };
  const rec = { ...server, _rev: cur._rev, _mtime: cur._mtime, _err: cur._err, _errRev: cur._errRev };
  for (const [f, [old, nw]] of Object.entries(d)) {
    rec[f] = nw;   // keep what the user typed
    base[f] = old; // and the value they started from, so the server can still detect a real conflict
  }
  rec._base = base;
  return rec;
}

// ------------------------------------------------------------------ push
function collectOps() {
  const creates = [], updates = [], deletes = [];
  for (const entity of PUSH_ORDER) {
    const rows = S.all(entity, { includeDeleted: true }).sort((a, b) => String(a._mtime || "").localeCompare(String(b._mtime || "")));
    for (const r of rows) {
      if (r._err && r._errRev === r._rev) continue; // refused before and not edited since
      if (r._del) {
        if (r._base) deletes.push({ entity, uuid: r.uuid, op: "delete", base_version: r._base.version, _rev: r._rev });
        continue;
      }
      const fields = S.diff(entity, r);
      if (!r._base) creates.push({ entity, uuid: r.uuid, op: "create", fields, _rev: r._rev });
      else if (Object.keys(fields).length) updates.push({ entity, uuid: r.uuid, op: "update", base_version: r._base.version, fields, _rev: r._rev });
    }
  }
  deletes.reverse(); // sales before the items they point at, etc.
  return [...creates, ...updates, ...deletes];
}

async function remapRefs(entity, from, to) {
  // Only locations can be remapped (same name created on two devices).
  if (entity !== "locations") return;
  const items = S.all("items").filter((i) => i.location_uuid === from);
  if (items.length) await S.putMany("items", items.map((i) => ({ ...i, location_uuid: to, _rev: (i._rev || 0) + 1 })));
}

async function applyResult(op, res) {
  const { entity, uuid } = op;
  const cur = S.getRaw(entity, uuid);
  const editedSince = cur && cur._rev !== op._rev;
  switch (res.status) {
    case "applied":
    case "merged":
    case "conflict": {
      if (!res.record) { await S.removeMany(entity, [uuid]); break; }
      let rec;
      if (editedSince && !cur._del) {
        rec = rebase(entity, { ...cur, _base: { ...res.record } }, res.record);
        for (const f of res.conflicts || []) {
          if (f.startsWith("custom.")) {   // plugin field: keep the server's value for that one key
            const k = f.slice(7), sv = (res.record.custom || {})[k];
            rec.custom = { ...(rec.custom || {}) }; rec._base.custom = { ...(rec._base.custom || {}) };
            if (sv === undefined) { delete rec.custom[k]; delete rec._base.custom[k]; } else { rec.custom[k] = sv; rec._base.custom[k] = sv; }
          } else { rec[f] = res.record[f]; rec._base[f] = res.record[f]; }
        }
      } else {
        rec = stored(res.record, cur);
      }
      await S.putMany(entity, [rec]);
      if (res.status !== "applied") {
        const what = res.conflicts?.length ? res.conflicts.join(", ") : "this record";
        await S.log("conflict", `${label(entity, res.record)}: kept the server's newer ${what}` +
          (op.op === "delete" ? " (it was changed elsewhere, so it wasn't deleted)" : ""));
      }
      break;
    }
    case "remapped": {
      await remapRefs(entity, uuid, res.remap_to);
      await S.removeMany(entity, [uuid]);
      if (res.record) await S.putMany(entity, [stored(res.record)]);
      await S.log("info", `${label(entity, res.record)} already existed on the server, so the two were combined.`);
      break;
    }
    case "deleted":
      await S.removeMany(entity, [uuid]);
      await S.log("conflict", `${label(entity, cur)} was deleted on the server; your unsynced changes to it were dropped.`);
      break;
    default: { // rejected
      if (!cur) break;
      // Keep the user's edits (they can fix or discard them); refresh what they're compared against.
      const base = cur._base && res.record ? rebase(entity, cur, res.record) : cur;
      const rec = { ...base, _err: res.error || "Refused by the server", _errRev: cur._rev };
      await S.putMany(entity, [rec]);
      await S.log("error", `${label(entity, cur)}: ${rec._err}`);
    }
  }
}

export function label(entity, r) {
  if (!r) return entity;
  const name = r.title || r.name || r.description || r.purpose || r.vendor || r.order_id || "";
  const kind = { items: "Item", sales: "Sale", expenses: "Expense", mileage: "Trip", locations: "Location", bulk_buys: "Bulk buy" }[entity] || entity;
  return name ? `${kind} “${name}”` : kind;
}

async function push(api) {
  const ops = collectOps();
  let epoch = null;
  for (let i = 0; i < ops.length; i += BATCH) {
    const batch = ops.slice(i, i + BATCH);
    emit({ phase: `Sending ${Math.min(i + BATCH, ops.length)} of ${ops.length} changes…` });
    const resp = await api.post("/api/v1/sync/push", { ops: batch.map((o, j) => ({ id: j, entity: o.entity, uuid: o.uuid, op: o.op, base_version: o.base_version, fields: o.fields })) });
    epoch = resp.epoch;
    for (const res of resp.results) await applyResult(batch[res.id], res);
  }
  return { pushed: ops.length, epoch };
}

// ------------------------------------------------------------------ pull
async function applyServerRows(entity, rows, seen = null) {
  const out = [];
  for (const row of rows) {
    if (seen) seen.add(row.uuid);
    out.push(rebase(entity, S.getRaw(entity, row.uuid), row));
  }
  if (out.length) await S.putMany(entity, out);
}

async function snapshot(api) {
  await S.setMeta("snapshot_needed", true);
  const st = await api.get("/api/v1/sync/state");
  for (const entity of st.entities) {
    const seen = new Set();
    let after = 0;
    for (;;) {
      emit({ phase: `Downloading ${entity.replace("_", " ")}…` });
      const page = await api.get(`/api/v1/sync/snapshot?entity=${entity}&after=${after}&limit=500`);
      await applyServerRows(entity, page.rows, seen);
      after = page.next_after;
      if (page.done) break;
    }
    // Server-side deletions we never heard about: drop rows that came from the server but aren't there now.
    const gone = S.all(entity, { includeDeleted: true }).filter((r) => r._base && !seen.has(r.uuid));
    if (gone.length) await S.removeMany(entity, gone.map((r) => r.uuid));
  }
  await S.setMetaMany({ epoch: st.epoch, cursor: st.cursor, snapshot_needed: false });
}

async function pull(api) {
  let cursor = await S.getMeta("cursor", 0);
  const epoch = await S.getMeta("epoch", "");
  let n = 0;
  for (;;) {
    emit({ phase: "Checking for changes…" });
    const d = await api.get(`/api/v1/sync/changes?since=${cursor}&epoch=${encodeURIComponent(epoch)}&limit=500`);
    const byEntity = new Map();
    for (const ch of d.changes) {
      if (!byEntity.has(ch.entity)) byEntity.set(ch.entity, { up: [], del: [] });
      if (ch.op === "delete") byEntity.get(ch.entity).del.push(ch.uuid);
      else byEntity.get(ch.entity).up.push(ch.record);
    }
    for (const [entity, { up, del }] of byEntity) {
      await applyServerRows(entity, up);
      const dropped = del.filter((u) => { const r = S.getRaw(entity, u); return r && S.isDirty(entity, r) && !r._del; });
      for (const u of dropped) await S.log("conflict", `${label(entity, S.getRaw(entity, u))} was deleted on the server; your unsynced changes to it were dropped.`);
      if (del.length) await S.removeMany(entity, del);
    }
    n += d.changes.length;
    cursor = d.cursor;
    await S.setMeta("cursor", cursor);
    if (!d.more) break;
  }
  return n;
}

// ------------------------------------------------------------------ photos & receipts
async function sendUploads(api) {
  for (const u of await S.uploads()) {
    const rec = S.getRaw(u.entity, u.uuid);
    if (!rec) { await S.dropUpload(u.key); continue; }
    if (!rec._base) continue; // the record itself isn't on the server yet
    emit({ phase: "Uploading photos…" });
    const path = u.entity === "items" ? `/api/v1/items/${u.uuid}/photo` : `/api/v1/expenses/${u.uuid}/receipt`;
    try {
      const server = await api.upload(path, u.name || "photo.jpg", u.type, u.b64);
      await S.putFile(server.photo_url || server.receipt_url, `data:${u.type};base64,${u.b64}`);
      await applyServerRows(u.entity, [server]);
      await S.dropUpload(u.key);
    } catch (e) {
      if (e.kind === "http" && e.status !== 404) { await S.log("error", `Photo for ${label(u.entity, rec)}: ${e.message}`); await S.dropUpload(u.key); }
      else throw e;
    }
  }
}

// ------------------------------------------------------------------ main entry
let running = null;
export function syncNow(opts = {}) {
  if (!running) running = run(opts).finally(() => { running = null; });
  return running;
}

async function run({ full = false } = {}) {
  const api = await client();
  if (!api.server || !api.token) return;
  emit({ running: true, phase: "Connecting…", lastError: null });
  try {
    let needSnapshot = full || !(await S.getMeta("epoch")) || (await S.getMeta("snapshot_needed", false));
    const { pushed, epoch } = await push(api);
    if (epoch && epoch !== (await S.getMeta("epoch"))) needSnapshot = true;
    let pulled = 0;
    if (needSnapshot) await snapshot(api);
    else {
      try { pulled = await pull(api); } catch (e) {
        if (e.kind !== "gone") throw e;
        await S.log("info", "The server's data was restored or tidied up; downloading a fresh copy.");
        await snapshot(api);
      }
    }
    await sendUploads(api);
    try { await S.setMeta("server_meta", await api.get("/api/v1/meta")); } catch { /* not essential */ }
    const now = new Date().toISOString();
    await S.setMeta("last_sync", now);
    if (pushed || pulled || needSnapshot) dataChanged();
    emit({ running: false, phase: "", lastSync: now, online: true, needsSignIn: false });
  } catch (e) {
    const offline = e instanceof ApiError && e.kind === "offline";
    const needsSignIn = e instanceof ApiError && e.kind === "auth";
    if (needsSignIn) await S.setMeta("needs_signin", true);
    if (!offline) await S.log("error", e.message || String(e));
    dataChanged();
    const msg = offline ? "Can't reach the server right now. Your changes are saved on this device and will sync when it's back."
      : needsSignIn ? "This device was signed out. Sign in again to resume syncing." : (e.message || String(e));
    emit({ running: false, phase: "", lastError: msg, online: offline ? false : true, needsSignIn });
  }
}

// ------------------------------------------------------------------ automatic syncing
let timer = null, debounce = null;
export async function startAuto() {
  status.lastSync = await S.getMeta("last_sync");
  status.needsSignIn = !!(await S.getMeta("needs_signin", false));
  emit();
  const tick = () => syncNow().catch(() => {});
  clearInterval(timer);
  timer = setInterval(tick, 5 * 60 * 1000);
  window.addEventListener("online", tick);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
  tick();
}

/** Call after a local save: sync a few seconds later (batches quick edits). */
export function soon() {
  emit();
  clearTimeout(debounce);
  debounce = setTimeout(() => syncNow().catch(() => {}), 2500);
}

export function refreshStatus() { emit(); }
