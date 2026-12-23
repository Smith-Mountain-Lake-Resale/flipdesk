"""JSON API for the FlipDesk apps (Windows / Android): pairing, offline sync, files.

All endpoints live under /api/v1/ and authenticate with `Authorization: Bearer <token>`
(not the browser session), so they are listed as public paths in web.py and
checked here instead.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..plugins import host as plugin_host
from .. import config, settings
from ..db import get_db
from ..models import ApiDevice, Expense, Item, Listing, Location, Notification, User
from ..services import authn, devices, linking, listing_rules, oidc, replication
from ..services.reports import EXPENSE_CATEGORIES, MARKETPLACES
from ..util import utcnow, verify_password
from .inventory import UPLOADS, save_upload

router = APIRouter(prefix="/api/v1")
_DUMMY = "scrypt$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


class Auth:
    def __init__(self, device: ApiDevice | None, user: User | None):
        self.device, self.user = device, user

    @property
    def is_admin(self) -> bool:
        return config.AUTH_MODE == "none" or bool(self.user and self.user.is_admin)

    @property
    def who(self) -> str:
        return f"app ({self.device.name})" if self.device else "app"


def require_device(request: Request, db: Session = Depends(get_db)) -> Auth:
    dev, user = devices.authenticate(db, request)
    return Auth(dev, user)


def _user_json(u: User | None) -> dict:
    if u is None:
        return {"username": "admin", "display_name": "Admin", "is_admin": True}
    return {"username": u.username, "display_name": u.display_name or u.username, "is_admin": bool(u.is_admin)}


def _server_json() -> dict:
    return {"app": config.APP_NAME, "version": config.APP_VERSION, "api": replication.API_VERSION,
            "public_url": settings.get("PUBLIC_URL") or None,
            "auth": {"mode": config.AUTH_MODE, "pairing": True,
                     "password": config.AUTH_MODE != "none"
                     and not (oidc.enabled() and settings.get("OIDC_DISABLE_PASSWORD_LOGIN"))}}


# ======================================================================= discovery & sign-in
@router.get("/server")
def server_info():
    """Public: lets an app confirm the address points at a FlipDesk server."""
    return _server_json()


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Expected a JSON body")
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected a JSON object")
    return data


def _token_response(db: Session, request: Request, user: User | None, body: dict) -> dict:
    token, dev = devices.issue_token(db, user, body.get("device_name") or "Device", body.get("platform"),
                                     body.get("app_version"), request)
    return {"token": token, "device": {"uuid": dev.uuid, "name": dev.name}, "user": _user_json(user),
            "server": _server_json(), "epoch": replication.epoch(db)}


@router.post("/auth/login")
async def api_login(request: Request, db: Session = Depends(get_db)):
    """Username + password (+ authenticator / recovery code when the account has one)."""
    body = await _json(request)
    if config.AUTH_MODE == "none":
        return _token_response(db, request, None, body)
    if not _server_json()["auth"]["password"]:
        raise HTTPException(403, "Password sign-in is disabled on this server. Use a pairing code.")
    username = str(body.get("username") or "").strip()
    ip = authn.client_ip(request)
    keys = (f"ip:{ip}", f"ipu:{ip}:{username.lower()}")
    wait = max(authn.login_throttle.blocked(keys[1]), authn.ip_throttle.blocked(keys[0]))
    if wait:
        raise HTTPException(429, f"Too many failed attempts. Try again in {wait // 60 + 1} minutes.")
    u = db.query(User).filter(func.lower(User.username) == username.lower()).first()
    ok = verify_password(str(body.get("password") or ""), u.password_hash if (u and u.has_password) else _DUMMY)
    if not u or not ok or not u.has_password:
        authn.login_throttle.fail(keys[1])
        authn.ip_throttle.fail(keys[0])
        raise HTTPException(401, "Invalid username or password.")
    if u.is_active is False:
        raise HTTPException(403, "This account is disabled.")
    authn.login_throttle.reset(keys[1])
    if authn.must_enroll(u, "password"):
        raise HTTPException(403, "Your administrator requires two-factor sign-in. Set it up in the web app "
                                 "first, or use a pairing code from the Account page.")
    if authn.mfa_needed_for(u, "password"):
        code = str(body.get("code") or "").strip()
        if not u.totp_enabled and not code:
            raise HTTPException(403, "This account signs in with a passkey. Use a pairing code from the "
                                     "Account page instead.")
        if not code:
            return {"mfa_required": True, "methods": ["totp", "recovery"] if u.totp_enabled else ["recovery"]}
        key = f"mfa:{u.id}"
        w = authn.mfa_throttle.blocked(key)
        if w:
            raise HTTPException(429, f"Too many wrong codes. Wait {w} seconds.")
        good = (authn.verify_totp(db, u, code) if u.totp_enabled and code.replace(" ", "").isdigit()
                else authn.use_recovery_code(db, u, code))
        if not good:
            authn.mfa_throttle.fail(key)
            raise HTTPException(401, "That code didn't work.")
        authn.mfa_throttle.reset(key)
    u.last_login = utcnow()
    db.commit()
    return _token_response(db, request, u, body)


@router.post("/auth/pair")
async def api_pair(request: Request, db: Session = Depends(get_db)):
    """Redeem a one-time code from Account → Apps & devices (works for SSO and passkey users too)."""
    body = await _json(request)
    pc = devices.redeem_pairing_code(db, request, str(body.get("code") or ""))
    user = db.get(User, pc.user_id) if pc.user_id else None
    if config.AUTH_MODE != "none" and (user is None or user.is_active is False):
        db.commit()
        raise HTTPException(403, "This account is disabled.")
    return _token_response(db, request, user, body)


@router.post("/auth/logout")
def api_logout(auth: Auth = Depends(require_device), db: Session = Depends(get_db)):
    if auth.device:
        dev = db.get(ApiDevice, auth.device.id)
        dev.revoked = True
        db.commit()
    return {"ok": True}


@router.get("/me")
def me(auth: Auth = Depends(require_device)):
    return {"user": _user_json(auth.user), "device": {"uuid": auth.device.uuid, "name": auth.device.name}
            if auth.device else None, "server": _server_json()}


@router.get("/meta")
def meta(auth: Auth = Depends(require_device)):
    """Reference data the app caches for offline use."""
    return {"server": _server_json(), "user": _user_json(auth.user),
            "currency_symbol": settings.get("CURRENCY_SYMBOL") or "$",
            "expense_categories": [{"name": c, "line": line, "description": d} for c, line, d in EXPENSE_CATEGORIES],
            "marketplaces": MARKETPLACES, "mileage_rates": settings.get("MILEAGE_RATES") or {},
            "public_url": settings.get("PUBLIC_URL") or None,
            "store_categories": listing_rules.store_categories(),
            "automations": {
                "dry_run": bool(settings.get("AUTOMATION_DRY_RUN")),
                "relist": bool(settings.get("RELIST_ENABLED")), "reprice": bool(settings.get("REPRICE_ENABLED")),
                "promote": bool(settings.get("PROMOTE_ENABLED")),
                "tiers": {"enabled": bool(settings.get("TIER_ENABLED")), "ids": listing_rules.tier_ids(),
                          "slot": "primary" if settings.get("TIER_SLOT") == "primary" else "secondary",
                          "days": int(settings.get("TIER_DAYS") or 90), "mode": settings.get("TIER_MODE")},
                "best_offer": {"enabled": bool(settings.get("BESTOFFER_ENABLED")),
                               "after_days": int(settings.get("BESTOFFER_AFTER_DAYS") or 0),
                               "accept_pct": float(settings.get("BESTOFFER_AUTO_ACCEPT_PCT") or 0),
                               "decline_pct": float(settings.get("BESTOFFER_AUTO_DECLINE_PCT") or 0)}},
            "print": _print_options(),
            "custom_fields": plugin_host.meta_fields(),
            "plugins": [{"id": p.id, "name": p.name, "version": p.version}
                        for p in plugin_host.plugins.values() if plugin_host.active(p.id)],
            "web_url": settings.get("PUBLIC_URL") or None}


def _print_options() -> dict:
    from ..services import labels as L, recon
    return {"label_layouts": [[k, v[0]] for k, v in L.LAYOUTS.items()], "default_layout": L.DEFAULT_LAYOUT,
            "recon_scopes": [[k, v] for k, v in recon.SCOPES.items()], "recon_sorts": [[k, v] for k, v in recon.SORTS.items()],
            "papers": [[k, v[0]] for k, v in recon.PAPERS.items()]}


# ======================================================================= sync
@router.get("/sync/state")
def sync_state(auth: Auth = Depends(require_device), db: Session = Depends(get_db)):
    return {"epoch": replication.epoch(db), "cursor": replication.cursor_now(db), "floor": replication.floor(db),
            "entities": replication.SNAPSHOT_ORDER}


@router.get("/sync/snapshot")
def sync_snapshot(entity: str, after: int = 0, limit: int = 500, auth: Auth = Depends(require_device),
                  db: Session = Depends(get_db)):
    if entity not in replication.SPECS:
        raise HTTPException(400, "Unknown entity")
    return {"epoch": replication.epoch(db),
            **replication.snapshot_page(db, entity, max(after, 0), min(max(limit, 1), 2000))}


@router.get("/sync/changes")
def sync_changes(since: int = 0, limit: int = 500, epoch: str = "", auth: Auth = Depends(require_device),
                 db: Session = Depends(get_db)):
    cur_epoch = replication.epoch(db)
    if (epoch and epoch != cur_epoch) or since < replication.floor(db):
        raise HTTPException(410, "Full re-sync required")
    out = replication.changes_since(db, max(since, 0), min(max(limit, 1), 2000))
    if auth.device:
        dev = db.get(ApiDevice, auth.device.id)
        dev.last_sync = utcnow()
        db.commit()
    return {"epoch": cur_epoch, **out}


@router.post("/sync/push")
async def sync_push(request: Request, auth: Auth = Depends(require_device), db: Session = Depends(get_db)):
    body = await _json(request)
    ops = body.get("ops") or []
    if not isinstance(ops, list) or len(ops) > 500:
        raise HTTPException(400, "ops must be a list of at most 500 operations")
    results = replication.push(db, [o for o in ops if isinstance(o, dict)], auth.who)
    return {"epoch": replication.epoch(db), "results": results}


# ======================================================================= files
def _by_uuid(db: Session, model, uuid: str):
    obj = db.query(model).filter(model.uuid == uuid).first()
    if obj is None:
        raise HTTPException(404, "Not found (sync first)")
    return obj


@router.put("/items/{uuid}/photo")
async def item_photo(uuid: str, request: Request, auth: Auth = Depends(require_device),
                     db: Session = Depends(get_db)):
    it = _by_uuid(db, Item, uuid)
    f = await request.form()
    path = await save_upload(f.get("file"), "items")
    if not path:
        raise HTTPException(400, "No file")
    it.photo = path
    db.commit()
    return replication.serialize(replication.SPECS["items"], it, replication.RefMap(db))


@router.put("/expenses/{uuid}/receipt")
async def expense_receipt(uuid: str, request: Request, auth: Auth = Depends(require_device),
                          db: Session = Depends(get_db)):
    e = _by_uuid(db, Expense, uuid)
    f = await request.form()
    path = await save_upload(f.get("file"), "receipts")
    if not path:
        raise HTTPException(400, "No file")
    e.receipt = path
    db.commit()
    return replication.serialize(replication.SPECS["expenses"], e, replication.RefMap(db))


@router.get("/files/{path:path}")
def files(path: str, auth: Auth = Depends(require_device)):
    p = (UPLOADS / path).resolve()
    root = UPLOADS.resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(404)
    return FileResponse(str(p), headers={"Cache-Control": "private, max-age=86400"})


# ======================================================================= online-only extras
@router.get("/notifications")
def notifications(limit: int = 50, auth: Auth = Depends(require_device), db: Session = Depends(get_db)):
    rows = db.query(Notification).order_by(Notification.ts.desc()).limit(min(max(limit, 1), 200)).all()
    return {"unread": db.query(Notification).filter(Notification.read.is_(False)).count(),
            "items": [{"id": n.id, "ts": n.ts.isoformat() + "Z", "kind": n.kind, "title": n.title, "body": n.body,
                       "link": n.link, "read": bool(n.read)} for n in rows]}


@router.post("/notifications/read-all")
def notifications_read(auth: Auth = Depends(require_device), db: Session = Depends(get_db)):
    db.query(Notification).filter(Notification.read.is_(False)).update({"read": True})
    db.commit()
    return {"ok": True}


@router.post("/actions/sync-ebay")
def sync_ebay(auth: Auth = Depends(require_device)):
    if not auth.is_admin:
        raise HTTPException(403, "Admins only")
    from ..services import scheduler
    for job in ("sync_listings", "sync_orders", "sync_finances"):
        scheduler.run_async(job)
    return {"ok": True, "started": ["sync_listings", "sync_orders", "sync_finances"]}


# ======================================================================= online actions
@router.post("/actions/link")
async def link_listing(request: Request, auth: Auth = Depends(require_device), db: Session = Depends(get_db)):
    """Attach an eBay listing to an inventory item (same rules as the web: auto-created items are merged)."""
    body = await _json(request)
    it = _by_uuid(db, Item, str(body.get("item_uuid") or ""))
    lst = db.query(Listing).filter_by(ebay_item_id=str(body.get("ebay_item_id") or "").strip()).first()
    if lst is None:
        raise HTTPException(404, "That eBay listing isn't on the server (sync first)")
    msg = linking.link_listing(db, it, lst)
    db.commit()
    db.refresh(it)
    refs = replication.RefMap(db)
    return {"message": msg, "item": replication.serialize(replication.SPECS["items"], it, refs),
            "listing": replication.serialize(replication.SPECS["listings"], lst, refs)}


# ----------------------------------------------------------------- printable PDFs
# The apps open PDFs in the system browser / PDF viewer, which can't send the bearer
# token, so they ask for a short-lived link instead.
_PRINT: dict[str, tuple[str, str, float]] = {}
PRINT_TTL = 300


def _print_url(request: Request, path: str, query: str) -> str:
    import secrets
    import time
    now = time.time()
    for k in [k for k, v in _PRINT.items() if v[2] < now]:
        _PRINT.pop(k, None)
    token = secrets.token_urlsafe(24)
    _PRINT[token] = (path, query, now + PRINT_TTL)
    from ..services.locations import public_base
    return f"{public_base(request)}/print/{token}"


@router.post("/print-link")
async def print_link(request: Request, auth: Auth = Depends(require_device), db: Session = Depends(get_db)):
    """{kind: "labels", locations: [uuid…] | "all", layout, copies, skip, cut}
       {kind: "reconcile", scope, sort, locations: [uuid…], unplaced, paper, orientation, signature}"""
    from urllib.parse import urlencode
    body = await _json(request)
    kind = body.get("kind")
    locs = body.get("locations") or []
    ids = []
    if isinstance(locs, list):
        ids = [i for (i,) in db.query(Location.id).filter(Location.uuid.in_([str(x) for x in locs][:500]))]
    if kind == "labels":
        q = {"layout": body.get("layout") or "", "copies": body.get("copies") or 1, "skip": body.get("skip") or 0,
             "cut": "0" if body.get("cut") is False else "1"}
        if locs == "all":
            q["all"] = "1"
        elif ids:
            q["ids"] = ",".join(map(str, ids))
        else:
            raise HTTPException(400, "Pick at least one location")
        return {"url": _print_url(request, "/locations/labels.pdf", urlencode(q)), "expires_in": PRINT_TTL}
    if kind == "reconcile":
        q = [("submitted", "1"), ("scope", body.get("scope") or "listed"), ("sort", body.get("sort") or "location"),
             ("unplaced", "0" if body.get("unplaced") is False else "1"), ("paper", body.get("paper") or "letter"),
             ("orientation", body.get("orientation") or "portrait"),
             ("signature", "0" if body.get("signature") is False else "1")] + [("loc", str(i)) for i in ids]
        return {"url": _print_url(request, "/inventory/reconcile.pdf", urlencode(q)), "expires_in": PRINT_TTL}
    raise HTTPException(400, "kind must be labels or reconcile")


print_router = APIRouter()


@print_router.get("/print/{token}")
def print_pdf(token: str, request: Request, db: Session = Depends(get_db)):
    import time
    ent = _PRINT.get(token)
    if not ent or ent[2] < time.time():
        raise HTTPException(404, "This print link has expired. Print again from the app.")
    path, query, _ = ent
    scope = dict(request.scope)
    scope["query_string"] = query.encode()
    scope["path"] = path
    req = Request(scope, request.receive)
    from . import locations as loc_router, recon as recon_router
    if path == "/locations/labels.pdf":
        return loc_router.labels_pdf(req, db)
    return recon_router.reconcile_pdf(req, db)
