from __future__ import annotations

import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import config, settings
from .db import SessionLocal, init_db
from .models import Notification, User
from .services import authn
from .services import locations as _locations  # noqa: F401  (registers location sync)
from .web import ADMIN_PATHS, BASE, ENROLL_PATHS, is_public, login_redirect, render


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    settings.invalidate()
    db = SessionLocal()
    try:
        if not settings.get("EBAY_VERIFICATION_TOKEN"):
            settings.set_one(db, "EBAY_VERIFICATION_TOKEN", "fd_" + secrets.token_urlsafe(40)[:60].replace("-", "_"))
    finally:
        db.close()
    from .services import locations as locsvc
    db = SessionLocal()
    try:
        n = locsvc.backfill(db)
        if n:
            print(f"[locations] linked {n} item(s) to shelf locations")
    finally:
        db.close()
    from .services import sync as syncsvc
    db = SessionLocal()
    try:
        n = syncsvc.repair_charge_attribution(db)
        if n:
            print(f"[finances] attached ad / separately-billed fees to {n} order(s)")
    except Exception as exc:  # never block startup
        db.rollback()
        print(f"[finances] fee attribution check skipped: {exc}")
    finally:
        db.close()
    from .services import replication
    db = SessionLocal()
    try:
        n = replication.backfill(db)
        if n:
            print(f"[replication] assigned sync ids to {n} existing row(s)")
    finally:
        db.close()
    from .plugins import host as plugin_host
    try:
        plugin_host.startup(app)
        n = sum(1 for p in plugin_host.plugins.values() if p.loaded)
        if n:
            print(f"[plugins] {n} plugin(s) loaded: {', '.join(sorted(i for i, p in plugin_host.plugins.items() if p.loaded))}")
        for pid, p in plugin_host.plugins.items():
            if p.error and pid in plugin_host.enabled_ids():
                print(f"[plugins] {pid} not loaded: {p.error}")
    except Exception as exc:  # never block startup
        print(f"[plugins] plugin loading failed: {exc}")
    from .services import scheduler
    scheduler.start()
    print(f"[{config.APP_NAME}] v{config.APP_VERSION} ready — database: {config.redacted_db_url()}")
    yield
    scheduler.shutdown()


app = FastAPI(title=config.APP_NAME, version=config.APP_VERSION, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    path = request.url.path
    if is_public(path):
        return await call_next(request)
    if config.AUTH_MODE != "none":
        db = SessionLocal()
        try:
            uid = request.session.get("uid")
            user = db.get(User, uid) if uid else None
            if user is None:
                has_users = db.query(User.id).first() is not None
            else:
                db.expunge(user)
        finally:
            db.close()
        # unknown, disabled or signed-out-everywhere sessions are dropped
        if user is None or user.is_active is False or (user.session_epoch or 0) != request.session.get("epoch", 0):
            if uid:  # stale/revoked session — drop it (but keep a pending MFA sign-in intact)
                request.session.clear()
            if user is None and not has_users:
                return RedirectResponse("/setup", status_code=303)
            if path.startswith("/api/"):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return login_redirect(request)
        request.state.user = user
        if authn.must_enroll(user, request.session.get("method", "password")):
            request.state.must_enroll = True
            if not any(path.startswith(p) for p in ENROLL_PATHS):
                return RedirectResponse("/account/mfa?required=1", status_code=303)
        if any(path.startswith(p) for p in ADMIN_PATHS) and not user.is_admin:
            return render(request, "error.html", {"code": 403, "detail": "This area is for admins only."}, status_code=403)
    db = SessionLocal()
    try:
        request.state.unread = db.query(Notification).filter(Notification.read.is_(False)).count()
    finally:
        db.close()
    return await call_next(request)


app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, session_cookie="flipdesk_session",
                   max_age=60 * 60 * 24 * 30, same_site="lax", https_only=config.SESSION_COOKIE_SECURE)


# The apps call /api/v1 with bearer tokens (never cookies), so any origin may.
_CORS = {"access-control-allow-origin": "*", "access-control-allow-headers": "Authorization, Content-Type",
         "access-control-allow-methods": "GET, POST, PUT, DELETE, OPTIONS", "access-control-max-age": "86400"}


@app.middleware("http")
async def api_cors(request: Request, call_next):
    if not request.url.path.startswith("/api/v1/"):
        return await call_next(request)
    if request.method == "OPTIONS":
        from fastapi.responses import Response
        return Response(status_code=204, headers=_CORS)
    resp = await call_next(request)
    for k, v in _CORS.items():
        resp.headers[k] = v
    return resp


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith(("/api/", "/ebay/account-deletion", "/static/")):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    return render(request, "error.html", {"code": exc.status_code, "detail": exc.detail}, status_code=exc.status_code)


@app.get("/health")
def health():
    from sqlalchemy import text

    from .db import engine
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
        return {"status": "ok", "version": config.APP_VERSION}
    except Exception as exc:  # pragma: no cover
        return JSONResponse({"status": "error", "error": str(exc)}, status_code=503)


from .routers import account, api_v1, auth, linking, locations, plugins_admin, pwa, recon, data, ebay_setup, inventory, ledger, reports, sales, system  # noqa: E402

for r in (api_v1.router, api_v1.print_router, pwa.router, auth.router, account.router, locations.router, recon.router, linking.router, inventory.router, sales.router, ledger.router, reports.router, ebay_setup.router,
          system.router, data.router, plugins_admin.router):
    app.include_router(r)
