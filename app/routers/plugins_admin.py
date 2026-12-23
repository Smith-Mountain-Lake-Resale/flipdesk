"""Settings → Plugins (admin) and plugin static files."""
from __future__ import annotations

import mimetypes

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from .. import settings
from ..db import get_db
from ..plugins import EVENTS, FILTERS, PLUGIN_API_VERSION, host
from ..routers.system import _save_group
from ..services import scheduler
from ..web import form, redirect, render

router = APIRouter()


def _ctx():
    rows = []
    for p in sorted(host.plugins.values(), key=lambda x: (x.source != "bundled", x.name.lower())):
        rows.append({
            "p": p, "enabled": p.id in host.enabled_ids(), "active": host.active(p.id),
            "settings": settings.group(f"plugin:{p.id}") if p.loaded else [],
            "runtime_error": host.errors.get(p.id),
            "fields": sum(len(s.fields) for s in host._sections if s.plugin == p.id),
            "jobs": [r.extra["name"] for r in host.jobs(p.id)],
        })
    return {"rows": rows, "events": EVENTS, "filters": FILTERS, "api_version": PLUGIN_API_VERSION,
            "locked": settings.locked_by("PLUGINS_ENABLED")}


def _locked(request):
    src = settings.locked_by("PLUGINS_ENABLED")
    if src:
        return redirect("/settings/plugins", request,
                        f"Which plugins are on is set by {src} (PLUGINS_ENABLED) — change it there and restart.", "err")
    return None


@router.get("/settings/plugins")
def plugins_page(request: Request):
    host.discover()   # pick up folders copied in by hand
    return render(request, "plugins.html", _ctx())


@router.post("/settings/plugins/{pid}/enable")
async def plugin_enable(pid: str, request: Request, db=Depends(get_db)):
    await form(request)
    if pid not in host.plugins:
        raise HTTPException(404)
    if (r := _locked(request)):
        return r
    ok, err = host.set_enabled(db, pid, True)
    if not ok:
        return redirect("/settings/plugins", request, f"{host.plugins[pid].name} couldn't be turned on: {err}", "err")
    scheduler.add_plugin_jobs(pid)
    return redirect(f"/settings/plugins#p-{pid}", request, f"{host.plugins[pid].name} is on.")


@router.post("/settings/plugins/{pid}/disable")
async def plugin_disable(pid: str, request: Request, db=Depends(get_db)):
    await form(request)
    if pid not in host.plugins:
        raise HTTPException(404)
    if (r := _locked(request)):
        return r
    host.set_enabled(db, pid, False)
    host.errors.pop(pid, None)
    return redirect(f"/settings/plugins#p-{pid}", request,
                    f"{host.plugins[pid].name} is off. Its data stays on your items in case you turn it back on.")


@router.post("/settings/plugins/{pid}/settings")
async def plugin_settings(pid: str, request: Request, db=Depends(get_db)):
    f = await form(request)
    if pid not in host.plugins:
        raise HTTPException(404)
    settings.set_many(db, _save_group(f, f"plugin:{pid}"))
    return redirect(f"/settings/plugins#p-{pid}", request, "Plugin settings saved.")


@router.post("/settings/plugins/install")
async def plugin_install(request: Request, db=Depends(get_db)):
    f = await form(request)
    up = f.get("file")
    if up is None or not getattr(up, "filename", ""):
        return redirect("/settings/plugins", request, "Choose a plugin .zip file.", "err")
    data = await up.read()
    try:
        pid = host.install_zip(data)
    except Exception as exc:
        return redirect("/settings/plugins", request, f"Couldn't install that plugin: {exc}", "err")
    p = host.plugins.get(pid)
    msg = f"Installed {p.name if p else pid}."
    if p and p.loaded:
        msg += " Restart FlipDesk to run the new version (the old one stays active until then)."
    elif p and p.error:
        return redirect("/settings/plugins", request, f"Installed {pid}, but its manifest has a problem: {p.error}", "err")
    else:
        msg += " Turn it on below."
    return redirect(f"/settings/plugins#p-{pid}", request, msg)


@router.post("/settings/plugins/{pid}/uninstall")
async def plugin_uninstall(pid: str, request: Request, db=Depends(get_db)):
    await form(request)
    p = host.plugins.get(pid)
    if p is None:
        raise HTTPException(404)
    if p.source != "installed":
        return redirect("/settings/plugins", request,
                        "Bundled plugins can't be removed — only plugins you installed. Turn it off instead.", "err")
    try:
        if pid in host.enabled_ids():
            host.set_enabled(db, pid, False)
        host.uninstall(pid)
    except ValueError as exc:
        return redirect("/settings/plugins", request, str(exc), "err")
    return redirect("/settings/plugins", request, f"Removed {p.name}. Values it stored on items are kept.")


@router.get("/plugins/{pid}/static/{path:path}")
def plugin_static(pid: str, path: str):
    """Files from a plugin's static/ folder (signed-in users)."""
    p = host.plugins.get(pid)
    if p is None or not host.active(pid):
        raise HTTPException(404)
    root = (p.path / "static").resolve()
    target = (root / path).resolve()
    if not str(target).startswith(str(root) + "/") or not target.is_file():
        raise HTTPException(404)
    return FileResponse(target, media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")
