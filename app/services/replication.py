"""Replication for offline-capable apps (Windows / Android clients).

How it works
------------
* Every replicated row has a stable ``uuid`` (clients create rows offline with
  their own uuid4) and a ``sync_version`` that goes up on every real change.
* SQLAlchemy mapper events append to ``sync_changes`` whenever a replicated row
  is inserted, updated or deleted - from the web UI, the eBay sync jobs, CSV
  imports or the API. Clients pull that feed with a cursor (the change id).
* Clients push edits as per-field ``[old, new]`` pairs. The server does a
  three-way merge per field: if the server value still equals ``old`` (nobody
  else touched it) or already equals ``new``, the edit is applied; otherwise
  the server value wins and the field is reported back as a conflict.
* A restore from a full export replaces every table, so it rotates the
  ``SYNC_EPOCH``; clients that see a new epoch start over with a snapshot.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import Index, event, func, inspect, text
from sqlalchemy.orm import Session

from .. import config
from ..db import engine
from ..models import (BulkBuy, Expense, Item, Listing, Location, MileageEntry, Sale, Setting, SyncChange,
                      new_uuid)
from ..util import parse_date, parse_iso, to_float, utcnow

API_VERSION = 3   # 2: sale tiers / Best Offer fields, /actions/link, /print-link; 3: item "custom" (plugin fields)
EPOCH_KEY = "SYNC_EPOCH"
FLOOR_KEY = "SYNC_FLOOR"
TOMBSTONE_DAYS = 180
# Change ids are allocated at INSERT time but become visible at COMMIT time. On
# PostgreSQL/MySQL a long transaction (an eBay sync) can commit a *lower* id
# after a client has already pulled past it, so the cursor never advances past
# changes younger than this window there. SQLite serialises writers: no window.
SETTLE_SECONDS = 0 if config.IS_SQLITE else 300


# ======================================================================= field types
def _ser(kind: str, v: Any) -> Any:
    if v is None:
        return None
    if kind == "date":
        return v.isoformat()[:10] if isinstance(v, (date, datetime)) else str(v)[:10]
    if kind == "datetime":
        return v.replace(microsecond=0).isoformat() + "Z" if isinstance(v, datetime) else str(v)
    if kind == "float":
        return round(float(v), 4)
    if kind == "int":
        return int(v)
    if kind == "bool":
        return bool(v)
    if kind == "json":
        return dict(v) if isinstance(v, dict) else v
    return v


def _parse(kind: str, v: Any, maxlen: int | None = None) -> Any:
    if v is None or (isinstance(v, str) and v.strip() == "" and kind != "bool"):
        return None
    if kind == "date":
        d = parse_date(str(v))
        if d is None:
            raise ValueError(f"not a date: {v!r}")
        return d
    if kind == "datetime":
        d = parse_iso(str(v))
        if d is None:
            d = parse_date(str(v))
            if d is None:
                raise ValueError(f"not a date/time: {v!r}")
            d = datetime.combine(d, datetime.min.time().replace(hour=12))
        return d
    if kind == "float":
        f = to_float(v, None)
        if f is None:
            raise ValueError(f"not a number: {v!r}")
        return f
    if kind == "int":
        f = to_float(v, None)
        if f is None:
            raise ValueError(f"not a number: {v!r}")
        return int(f)
    if kind == "bool":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
    s = str(v).strip()
    return s[:maxlen] if maxlen else s


def _same(kind: str, a: Any, b: Any) -> bool:
    """Compare two *serialized* values."""
    if kind == "json":
        return (a or {}) == (b or {})
    if kind == "float" and a is not None and b is not None:
        try:
            return abs(float(a) - float(b)) < 0.00005
        except (TypeError, ValueError):
            return False
    if kind in ("str", "text") or kind.startswith("ref:"):
        a = a if a not in ("",) else None
        b = b if b not in ("",) else None
    if kind == "date":
        a = a[:10] if isinstance(a, str) else a
        b = b[:10] if isinstance(b, str) else b
    if kind == "datetime" and isinstance(a, str) and isinstance(b, str):
        pa, pb = parse_iso(a), parse_iso(b)
        if pa and pb:
            return pa.replace(microsecond=0) == pb.replace(microsecond=0)
    return a == b


# ======================================================================= entity specs
@dataclass
class Spec:
    name: str
    model: type
    fields: dict[str, str]                      # serialized name -> kind ("ref:<entity>" for FKs)
    writable: set[str]
    required: set[str] = field(default_factory=set)
    maxlen: dict[str, int] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)   # serialized ref name -> FK column attribute
    extra: Callable[[Any], dict] | None = None   # computed read-only values


def _photo_url(path: str | None) -> str | None:
    return f"/api/v1/files/{path}" if path else None


SPECS: dict[str, Spec] = {}


def _spec(s: Spec) -> None:
    SPECS[s.name] = s


_spec(Spec("locations", Location,
           {"code": "str", "name": "str", "description": "str", "created_at": "datetime"},
           writable={"name", "description"}, required={"name"}, maxlen={"name": 255, "description": 255}))

_spec(Spec("bulk_buys", BulkBuy,
           {"name": "str", "purchase_date": "date", "total_cost": "float", "source": "str", "notes": "text",
            "created_at": "datetime"},
           writable={"name", "purchase_date", "total_cost", "source", "notes"}, required={"name"},
           maxlen={"name": 255, "source": 255}))

_ITEM_WRITABLE = {"sku", "title", "quantity", "cost", "source", "purchase_date", "location_uuid", "category", "brand",
                  "condition", "notes", "bulk_buy_uuid", "original_price", "min_price", "relist_enabled",
                  "reprice_enabled", "promote_enabled", "tier_enabled", "best_offer_enabled", "status", "custom"}
_spec(Spec("items", Item,
           {"id": "int", "sku": "str", "title": "str", "status": "str", "quantity": "int", "quantity_sold": "int",
            "cost": "float", "source": "str", "purchase_date": "date", "storage_location": "str",
            "location_uuid": "ref:locations", "category": "str", "brand": "str", "condition": "str", "notes": "text",
            "image_url": "str", "bulk_buy_uuid": "ref:bulk_buys", "current_ebay_item_id": "str",
            "original_price": "float", "min_price": "float", "relist_enabled": "bool", "reprice_enabled": "bool",
            "promote_enabled": "bool", "tier_enabled": "bool", "best_offer_enabled": "bool", "tier_since": "datetime",
            "listed_at": "datetime", "sold_at": "datetime", "written_off_at": "date",
            "custom": "json",          # plugin field values {"<plugin>.<field>": value} - merged key by key
            "created_at": "datetime", "updated_at": "datetime"},
           writable=_ITEM_WRITABLE, required={"title"},
           maxlen={"sku": 120, "title": 500, "source": 255, "category": 255, "brand": 255, "condition": 80},
           refs={"location_uuid": "location_id", "bulk_buy_uuid": "bulk_buy_id"},
           extra=lambda o: {"photo_url": _photo_url(o.photo)}))

_spec(Spec("listings", Listing,
           {"ebay_item_id": "str", "item_uuid": "ref:items", "title": "str", "sku": "str", "price": "float",
            "currency": "str", "quantity": "int", "quantity_sold": "int", "listing_type": "str", "status": "str",
            "watch_count": "int", "image_url": "str", "url": "str", "start_time": "datetime", "end_time": "datetime",
            "promoted": "bool", "duration": "str", "previous_ebay_item_id": "str", "relisted_as": "str",
            "store_cat_id": "str", "store_cat2_id": "str", "best_offer": "bool", "pending_relist": "bool",
            "created_at": "datetime"},
           writable=set(), refs={"item_uuid": "item_id"}))

_SALE_MANUAL = {"marketplace", "order_id", "sale_date", "quantity", "sale_price", "shipping_charged", "tax_collected",
                "marketplace_fees", "ad_fees", "shipping_cost", "refund_amount", "status", "buyer_city",
                "buyer_state", "buyer_country", "title"}
_SALE_ALWAYS = {"other_fees", "cogs_override", "restocked", "notes", "item_uuid"}
_spec(Spec("sales", Sale,
           {"id": "int", "marketplace": "str", "order_id": "str", "line_item_id": "str", "item_uuid": "ref:items",
            "ebay_item_id": "str", "title": "str", "sku": "str", "quantity": "int", "sale_date": "datetime",
            "sale_price": "float", "shipping_charged": "float", "tax_collected": "float",
            "marketplace_fees": "float", "ad_fees": "float", "shipping_cost": "float", "other_fees": "float",
            "refund_amount": "float", "refund_date": "datetime", "cogs_override": "float", "status": "str",
            "fulfillment_status": "str", "restocked": "bool", "buyer_city": "str", "buyer_state": "str",
            "buyer_country": "str", "notes": "text", "source": "str", "created_at": "datetime"},
           writable=_SALE_MANUAL | _SALE_ALWAYS, required={"sale_date"},
           maxlen={"marketplace": 40, "order_id": 80, "title": 500, "buyer_city": 120, "buyer_state": 120,
                   "buyer_country": 2, "status": 30},
           refs={"item_uuid": "item_id"}))

_spec(Spec("expenses", Expense,
           {"expense_date": "date", "category": "str", "description": "str", "vendor": "str", "amount": "float",
            "item_uuid": "ref:items", "bulk_buy_uuid": "ref:bulk_buys", "source": "str", "created_at": "datetime"},
           writable={"expense_date", "category", "description", "vendor", "amount", "item_uuid", "bulk_buy_uuid"},
           required={"expense_date", "amount"},
           maxlen={"category": 80, "description": 500, "vendor": 255},
           refs={"item_uuid": "item_id", "bulk_buy_uuid": "bulk_buy_id"},
           extra=lambda o: {"receipt_url": _photo_url(o.receipt)}))

_spec(Spec("mileage", MileageEntry,
           {"trip_date": "date", "miles": "float", "purpose": "str", "start_location": "str", "end_location": "str",
            "round_trip": "bool", "created_at": "datetime"},
           writable={"trip_date", "miles", "purpose", "start_location", "end_location", "round_trip"},
           required={"trip_date", "miles"},
           maxlen={"purpose": 500, "start_location": 255, "end_location": 255}))

ENTITY_OF = {s.model: s.name for s in SPECS.values()}
# Order matters: referenced entities first so a fresh snapshot can resolve links.
SNAPSHOT_ORDER = ["locations", "bulk_buys", "items", "listings", "sales", "expenses", "mileage"]


# ======================================================================= change capture
def _has_changes(target) -> bool:
    st = inspect(target)
    for attr in st.mapper.column_attrs:
        if attr.key == "sync_version":
            continue
        if st.attrs[attr.key].history.has_changes():
            return True
    return False


def _log(connection, entity: str, uuid: str | None, op: str) -> None:
    if uuid:
        connection.execute(SyncChange.__table__.insert().values(entity=entity, uuid=uuid, op=op, ts=utcnow()))


def _register(model: type, entity: str) -> None:
    @event.listens_for(model, "before_insert")
    def _bi(mapper, connection, target):  # noqa: ANN001
        if not target.uuid:
            target.uuid = new_uuid()
        target.sync_version = target.sync_version or 1

    @event.listens_for(model, "before_update")
    def _bu(mapper, connection, target):  # noqa: ANN001
        if _has_changes(target):
            target.sync_version = (target.sync_version or 0) + 1
            if not target.uuid:
                target.uuid = new_uuid()
            target._fd_changed = True

    @event.listens_for(model, "after_insert")
    def _ai(mapper, connection, target):  # noqa: ANN001
        _log(connection, entity, target.uuid, "upsert")

    @event.listens_for(model, "after_update")
    def _au(mapper, connection, target):  # noqa: ANN001
        if getattr(target, "_fd_changed", False):
            target._fd_changed = False
            _log(connection, entity, target.uuid, "upsert")

    @event.listens_for(model, "after_delete")
    def _ad(mapper, connection, target):  # noqa: ANN001
        _log(connection, entity, target.uuid, "delete")


for _s in SPECS.values():
    _register(_s.model, _s.name)


# ======================================================================= epoch / housekeeping
def _setting(db: Session, key: str) -> str | None:
    row = db.get(Setting, key)
    return row.value if row else None


def _set_setting(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value, encrypted=False))
    else:
        row.value = value


def epoch(db: Session) -> str:
    e = _setting(db, EPOCH_KEY)
    if not e:
        e = secrets.token_hex(8)
        _set_setting(db, EPOCH_KEY, e)
        db.commit()
    return e


def rotate_epoch(db: Session) -> str:
    """Force every app to re-download (after a full restore replaced all tables)."""
    e = secrets.token_hex(8)
    _set_setting(db, EPOCH_KEY, e)
    db.commit()
    return e


def floor(db: Session) -> int:
    try:
        return int(_setting(db, FLOOR_KEY) or 0)
    except ValueError:
        return 0


def cursor_now(db: Session) -> int:
    return int(db.query(func.max(SyncChange.id)).scalar() or 0)


def backfill(db: Session) -> int:
    """Give pre-1.7 rows a uuid and make sure the uuid columns are indexed."""
    n = 0
    for spec in SPECS.values():
        m = spec.model
        rows = db.query(m).filter(m.uuid.is_(None)).all()
        for r in rows:
            r.uuid = new_uuid()
            r.sync_version = r.sync_version or 1
        n += len(rows)
    # Rows that got a uuid here were never in the feed; that's fine: clients
    # always begin with a snapshot.
    db.commit()
    insp = inspect(engine)
    for spec in SPECS.values():
        t = spec.model.__table__
        have = {tuple(ix["column_names"]) for ix in insp.get_indexes(t.name)}
        if ("uuid",) not in have:
            try:
                Index(f"ix_{t.name}_uuid", t.c.uuid).create(engine)
            except Exception as exc:  # pragma: no cover - index exists under another name
                print(f"[replication] uuid index on {t.name}: {exc.__class__.__name__}")
    epoch(db)
    return n


def compact(db: Session) -> int:
    """Drop feed rows superseded by a newer change to the same record, then
    tombstones older than TOMBSTONE_DAYS (raising the floor so clients that
    have been offline longer than that do a fresh snapshot)."""
    res = db.execute(text(
        "DELETE FROM sync_changes WHERE id NOT IN "
        "(SELECT m FROM (SELECT MAX(id) AS m FROM sync_changes GROUP BY entity, uuid) latest_change)"))
    n = res.rowcount or 0
    cutoff = utcnow() - timedelta(days=TOMBSTONE_DAYS)
    old = db.query(func.max(SyncChange.id)).filter(SyncChange.op == "delete", SyncChange.ts < cutoff).scalar()
    if old:
        n += db.query(SyncChange).filter(SyncChange.op == "delete", SyncChange.ts < cutoff).delete()
        _set_setting(db, FLOOR_KEY, str(max(floor(db), int(old))))
    db.commit()
    return n


# ======================================================================= serialization
class RefMap:
    """Lazy id <-> uuid maps for FK translation (one per request)."""

    def __init__(self, db: Session):
        self.db = db
        self._id2u: dict[str, dict[int, str]] = {}
        self._u2id: dict[str, dict[str, int]] = {}

    def _load(self, entity: str) -> None:
        if entity in self._id2u:
            return
        m = SPECS[entity].model
        rows = self.db.query(m.id, m.uuid).all()
        self._id2u[entity] = {i: u for i, u in rows if u}
        self._u2id[entity] = {u: i for i, u in rows if u}

    def uuid(self, entity: str, id_: int | None) -> str | None:
        if id_ is None:
            return None
        self._load(entity)
        u = self._id2u[entity].get(id_)
        if u is None:  # created during this request
            m = SPECS[entity].model
            u = self.db.query(m.uuid).filter(m.id == id_).scalar()
            if u:
                self._id2u[entity][id_] = u
        return u

    def id(self, entity: str, uuid: str | None) -> int | None:
        if not uuid:
            return None
        self._load(entity)
        i = self._u2id[entity].get(uuid)
        if i is None:
            m = SPECS[entity].model
            i = self.db.query(m.id).filter(m.uuid == uuid).scalar()
            if i is not None:
                self._u2id[entity][uuid] = i
        return i


def serialize(spec: Spec, obj, refs: RefMap) -> dict:
    out: dict[str, Any] = {"uuid": obj.uuid, "version": obj.sync_version or 1}
    for name, kind in spec.fields.items():
        if kind.startswith("ref:"):
            out[name] = refs.uuid(kind[4:], getattr(obj, spec.refs[name]))
        else:
            out[name] = _ser(kind, getattr(obj, name, None))
    if spec.extra:
        out.update(spec.extra(obj))
    return out


def get_by_uuid(db: Session, spec: Spec, uuid: str):
    return db.query(spec.model).filter(spec.model.uuid == uuid).first()


# ======================================================================= pull
def snapshot_page(db: Session, entity: str, after: int, limit: int) -> dict:
    spec = SPECS[entity]
    m = spec.model
    rows = db.query(m).filter(m.id > after).order_by(m.id).limit(limit).all()
    refs = RefMap(db)
    return {"entity": entity, "rows": [serialize(spec, r, refs) for r in rows],
            "next_after": rows[-1].id if rows else after, "done": len(rows) < limit}


def changes_since(db: Session, since: int, limit: int) -> dict:
    batch = db.query(SyncChange).filter(SyncChange.id > since).order_by(SyncChange.id).limit(limit).all()
    more = len(batch) == limit
    cursor = batch[-1].id if batch else since
    if SETTLE_SECONDS and batch:
        young = utcnow() - timedelta(seconds=SETTLE_SECONDS)
        first_young = next((c.id for c in batch if c.ts and c.ts > young), None)
        if first_young is not None:
            cursor = max(since, first_young - 1)
    latest: dict[tuple[str, str], int] = {}
    for c in batch:
        latest[(c.entity, c.uuid)] = c.id
    refs = RefMap(db)
    out = []
    for (entity, uuid), cid in sorted(latest.items(), key=lambda kv: kv[1]):
        spec = SPECS.get(entity)
        if spec is None:
            continue
        obj = get_by_uuid(db, spec, uuid)
        if obj is None:
            out.append({"entity": entity, "uuid": uuid, "op": "delete"})
        else:
            out.append({"entity": entity, "uuid": uuid, "op": "upsert", "record": serialize(spec, obj, refs)})
    return {"cursor": cursor, "more": more, "changes": out}


# ======================================================================= push
class Rejected(Exception):
    pass


@dataclass
class Ctx:
    db: Session
    refs: RefMap
    who: str  # "app (Jason's phone)" - for item timeline entries


def _assign(ctx: Ctx, spec: Spec, obj, name: str, value: Any) -> None:
    """Set one serialized field on a model object (value already serialized-form)."""
    kind = spec.fields[name]
    if spec.name == "items" and name == "status":
        return  # handled by _item_status_change (written off <-> back in inventory)
    if spec.name == "items" and name == "location_uuid":
        loc = None
        if value not in (None, ""):
            lid = ctx.refs.id("locations", str(value))
            if lid is None:
                raise Rejected(f"location_uuid: unknown location {value}")
            loc = ctx.db.get(Location, lid)
        # keep the text mirror in step, or the before_flush location listener undoes it
        obj.location = loc
        obj.location_id = loc.id if loc else None
        obj.storage_location = loc.name if loc else None
        return
    if kind.startswith("ref:"):
        target = kind[4:]
        if value in (None, ""):
            setattr(obj, spec.refs[name], None)
            return
        rid = ctx.refs.id(target, str(value))
        if rid is None:
            raise Rejected(f"{name}: unknown {target} {value}")
        setattr(obj, spec.refs[name], rid)
        return
    if kind == "json":
        from ..plugins import host
        try:
            setattr(obj, name, host.clean_custom(value or {}))
        except ValueError as exc:
            raise Rejected(f"{name}: {exc}") from None
        return
    parsed = _parse(kind, value, spec.maxlen.get(name))
    setattr(obj, name, parsed)


def _current(ctx: Ctx, spec: Spec, obj, name: str) -> Any:
    kind = spec.fields[name]
    if kind.startswith("ref:"):
        return ctx.refs.uuid(kind[4:], getattr(obj, spec.refs[name]))
    return _ser(kind, getattr(obj, name, None))


def _writable(spec: Spec, obj) -> set[str]:
    if spec.name == "sales" and obj is not None and obj.source == "ebay_sync":
        return _SALE_ALWAYS
    return spec.writable


def _validate_values(spec: Spec, name: str, value: Any) -> None:
    if spec.name == "items" and name == "status" and value not in ("unlisted", "listed", "sold", "written_off"):
        raise Rejected(f"status: unsupported value {value!r}")
    if spec.name == "sales" and name == "status" and value not in (
            "completed", "partially_refunded", "refunded", "cancelled"):
        raise Rejected(f"status: unsupported value {value!r}")
    if name in ("quantity",) and value is not None and _parse("int", value) < 1:
        raise Rejected("quantity must be at least 1")


# ----------------------------------------------------------------- entity hooks
def _before_create(ctx: Ctx, spec: Spec, obj, vals: dict) -> dict | None:
    """Returns a remap result instead of creating, when the row already exists by a natural key."""
    if spec.name == "locations":
        from . import locations as locsvc
        existing = locsvc.find_by_name(ctx.db, str(vals.get("name") or ""))
        if existing is not None:
            return {"status": "remapped", "remap_to": existing.uuid}
    return None


def _fill_defaults(ctx: Ctx, spec: Spec, obj) -> None:
    """Server-owned values for a row created by an app (runs before the first flush)."""
    db = ctx.db
    if spec.name == "locations":
        from . import locations as locsvc
        obj.code = locsvc._next_code(db)
    elif spec.name == "items":
        obj.status = "unlisted"
        obj.quantity = obj.quantity or 1
    elif spec.name == "sales":
        obj.source = "manual"
        obj.line_item_id = "1"
        obj.marketplace = obj.marketplace or "Other"
        obj.quantity = obj.quantity or 1
        obj.status = obj.status or "completed"
        if not obj.order_id:
            obj.order_id = f"manual-{new_uuid().replace('-', '')[:10]}"
        if not obj.title:
            it = db.get(Item, obj.item_id) if obj.item_id else None
            obj.title = it.title if it else "Sale"
        for f in ("sale_price", "shipping_charged", "tax_collected", "marketplace_fees", "ad_fees",
                  "shipping_cost", "other_fees", "refund_amount"):
            if getattr(obj, f) is None:
                setattr(obj, f, 0.0)
    elif spec.name == "expenses":
        obj.source = "manual"
        obj.category = obj.category or "Other expenses"
    elif spec.name == "bulk_buys":
        obj.total_cost = obj.total_cost or 0.0


def _item_status_change(ctx: Ctx, it: Item, new_status: str) -> None:
    from .sync import add_event, refresh_item_status
    if new_status == "written_off" and it.status != "written_off":
        it.status = "written_off"
        it.written_off_at = utcnow().date()
        add_event(ctx.db, it, "written_off", f"Written off from {ctx.who}")
    elif new_status != "written_off" and it.status == "written_off":
        it.status = "unlisted"
        it.written_off_at = None
        add_event(ctx.db, it, "restored", f"Back in inventory (from {ctx.who})")
        ctx.db.flush()
        ctx.db.refresh(it)
        refresh_item_status(ctx.db, it)
    # any other status is computed from listings and sales - ignore


def _after_write(ctx: Ctx, spec: Spec, obj, created: bool, applied: dict, before: dict) -> None:
    from .sync import add_event, refresh_item_status
    db = ctx.db
    if spec.name == "items":
        db.flush()
        if created:
            add_event(db, obj, "created", f"Added from {ctx.who}")
        elif "cost" in applied:
            add_event(db, obj, "cost", f"Cost set to {obj.cost if obj.cost is not None else '—'} (from {ctx.who})")
        if "status" in applied:
            _item_status_change(ctx, obj, applied["status"])
        elif obj.status != "written_off":
            db.flush()
            db.refresh(obj)
            refresh_item_status(db, obj)
    elif spec.name == "locations" and "name" in applied and not created:
        from . import locations as locsvc
        locsvc.rename(db, obj, obj.name)
    elif spec.name == "sales":
        db.flush()
        touched = {i for i in (before.get("item_id"), obj.item_id) if i}
        for iid in touched:
            it = db.get(Item, iid)
            if it is None:
                continue
            if created and iid == obj.item_id:
                add_event(db, it, "sold", f"Sold on {obj.marketplace} for {obj.sale_price or 0:.2f} ({ctx.who})")
            db.flush()
            db.refresh(it)
            refresh_item_status(db, it)


def _delete(ctx: Ctx, spec: Spec, obj) -> None:
    from .sync import refresh_item_status
    db = ctx.db
    if spec.name == "listings":
        raise Rejected("eBay listings are managed by sync")
    if spec.name == "sales":
        if obj.source == "ebay_sync":
            raise Rejected("eBay sales are managed by sync and can't be deleted")
        iid = obj.item_id
        db.delete(obj)
        db.flush()
        if iid and (it := db.get(Item, iid)):
            db.refresh(it)
            refresh_item_status(db, it)
        return
    if spec.name == "items":
        for lst in obj.listings:
            lst.item_id = None
        for s in obj.sales:
            s.item_id = None
    if spec.name == "locations":
        for it in list(obj.items):
            it.location_id = None
            it.location = None
            it.storage_location = None
    if spec.name == "bulk_buys":
        for it in obj.items:
            it.bulk_buy_id = None
    db.delete(obj)


def _merge_json(cur: dict, old: dict, new: dict, name: str, conflicts: list[str]) -> tuple[dict, bool]:
    if not isinstance(new, dict) or not isinstance(old, dict):
        raise Rejected(f"{name} must be an object")
    out, changed = dict(cur), False
    for key in set(old) | set(new):
        n, o, c = new.get(key), old.get(key), cur.get(key)
        if n == o or n == c:        # the app didn't change it, or already agrees with the server
            continue
        if o == c:
            if n in (None, ""):
                out.pop(key, None)
            else:
                out[key] = n
            changed = True
        else:
            conflicts.append(f"{name}.{key}")
    return out, changed


# ----------------------------------------------------------------- one operation
def _norm_fields(raw: Any) -> dict[str, tuple[Any, Any]]:
    out = {}
    for k, v in (raw or {}).items():
        if isinstance(v, (list, tuple)) and len(v) == 2:
            out[k] = (v[0], v[1])
        elif isinstance(v, dict) and "new" in v:
            out[k] = (v.get("old"), v.get("new"))
        else:
            out[k] = (None, v)
    return out


def apply_op(ctx: Ctx, op: dict) -> dict:
    db = ctx.db
    entity, uuid, kind = op.get("entity"), op.get("uuid"), op.get("op")
    res: dict[str, Any] = {"id": op.get("id"), "entity": entity, "uuid": uuid}
    spec = SPECS.get(entity or "")
    if spec is None or not uuid or kind not in ("create", "update", "delete"):
        return {**res, "status": "rejected", "error": "bad operation"}
    obj = get_by_uuid(db, spec, uuid)

    if kind == "delete":
        if obj is None:
            return {**res, "status": "applied", "record": None}
        base = op.get("base_version")
        if base is not None and (obj.sync_version or 1) > int(base):
            return {**res, "status": "conflict", "error": "changed on the server since you last synced",
                    "record": serialize(spec, obj, ctx.refs)}
        _delete(ctx, spec, obj)
        return {**res, "status": "applied", "record": None}

    fields = _norm_fields(op.get("fields"))
    unknown = [k for k in fields if k not in spec.fields]
    if unknown:
        return {**res, "status": "rejected", "error": f"unknown field(s): {', '.join(unknown)}"}

    created = False
    if obj is None:
        if kind == "update":
            return {**res, "status": "deleted", "record": None}
        missing = [r for r in spec.required if fields.get(r, (None, None))[1] in (None, "")]
        if missing:
            return {**res, "status": "rejected", "error": f"required: {', '.join(sorted(missing))}"}
        obj = spec.model()
        obj.uuid = uuid
        remap = _before_create(ctx, spec, obj, {k: v[1] for k, v in fields.items()})
        if remap:
            return {**res, **remap, "record": serialize(spec, get_by_uuid(db, spec, remap["remap_to"]), ctx.refs)}
        created = True

    allowed = _writable(spec, None if created else obj)
    before = {"item_id": getattr(obj, "item_id", None)}
    applied: dict[str, Any] = {}
    conflicts: list[str] = []
    for name, (old, new) in fields.items():
        if name not in allowed:
            if created or not _same(spec.fields[name], _current(ctx, spec, obj, name), new):
                conflicts.append(name)  # read-only here; server value stands
            continue
        _validate_values(spec, name, new)
        if created:
            _assign(ctx, spec, obj, name, new)
            applied[name] = new
            continue
        cur = _current(ctx, spec, obj, name)
        k = spec.fields[name]
        if k == "json":           # three-way merge key by key, so two devices can edit different fields
            merged, changed = _merge_json(cur or {}, old or {}, new or {}, name, conflicts)
            if changed:
                _assign(ctx, spec, obj, name, merged)
                applied[name] = merged
            continue
        if _same(k, cur, new):
            continue
        if _same(k, cur, old):
            _assign(ctx, spec, obj, name, new)
            applied[name] = new
        else:
            conflicts.append(name)
    if created:
        _fill_defaults(ctx, spec, obj)
    if spec.name == "items" and (created or applied):
        from ..plugins import PluginError, host
        try:
            host.emit("item.before_save", obj, db, "app")
        except PluginError as exc:
            raise Rejected(str(exc)) from None
    if created:
        db.add(obj)
        db.flush()
    _after_write(ctx, spec, obj, created, applied, before)
    db.flush()
    status = "conflict" if conflicts and not applied and not created else ("merged" if conflicts else "applied")
    return {**res, "status": status, "conflicts": conflicts, "record": serialize(spec, obj, ctx.refs)}


def _plugin_events(db: Session, op: dict, r: dict) -> None:
    from ..plugins import host
    ent = op.get("entity")
    if r.get("status") not in ("applied", "merged") or ent not in ("items", "sales"):
        return
    spec = SPECS[ent]
    obj = get_by_uuid(db, spec, op.get("uuid")) if op.get("op") != "delete" else None
    if ent == "items":
        if obj is not None:
            host.emit("item.saved", obj, db, op.get("op") == "create")
    elif obj is not None and op.get("op") == "create":
        host.emit("sale.created", obj, db)


def push(db: Session, ops: list[dict], who: str) -> list[dict]:
    """Apply client operations in order. Each one commits on its own so a bad
    row never blocks the rest of the queue."""
    results = []
    for op in ops:
        ctx = Ctx(db=db, refs=RefMap(db), who=who)
        try:
            r = apply_op(ctx, op)
            if r["status"] in ("rejected",):
                db.rollback()
            else:
                db.commit()
                _plugin_events(db, op, r)
        except (Rejected, ValueError) as exc:
            db.rollback()
            r = {"id": op.get("id"), "entity": op.get("entity"), "uuid": op.get("uuid"), "status": "rejected",
                 "error": str(exc)}
        except Exception as exc:  # integrity errors etc.
            db.rollback()
            r = {"id": op.get("id"), "entity": op.get("entity"), "uuid": op.get("uuid"), "status": "rejected",
                 "error": f"{exc.__class__.__name__}: {str(exc).splitlines()[0][:200]}"}
        if r["status"] == "rejected":  # let the client re-sync to the server's truth
            spec = SPECS.get(op.get("entity") or "")
            obj = get_by_uuid(db, spec, op.get("uuid")) if spec and op.get("uuid") else None
            r["record"] = serialize(spec, obj, RefMap(db)) if obj is not None else None
        results.append(r)
    return results
