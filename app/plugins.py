"""FlipDesk plugin host.

A plugin is a folder with a ``plugin.toml`` manifest and Python code exposing ``register(api)``.
Bundled plugins live in ``<install>/plugins``; plugins you add live in ``CONFIG_DIR/plugins``
(the mapped /config volume). Admins enable and configure them in Settings → Plugins.

Everything a plugin can do goes through the ``PluginAPI`` object it receives: custom item
fields, settings, event hooks and filters, item-page panels, dashboard cards, menu entries,
its own pages (a FastAPI router), templates, static files, scheduled jobs and a small key/value
store. See docs/PLUGINS.md for the full guide.

Plugins run in the FlipDesk process with full access — only install plugins you trust.
"""
from __future__ import annotations

import importlib.util
import io
import json
import logging
import re
import shutil
import sys
import tomllib
import traceback
import types
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import config

log = logging.getLogger("flipdesk.plugins")

PLUGIN_API_VERSION = 1
BUNDLED_DIR = Path(__file__).resolve().parent.parent / "plugins"
INSTALLED_DIR = config.CONFIG_DIR / "plugins"
DATA_ROOT = config.DATA_DIR / "plugin-data"
ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
FIELD_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
FIELD_TYPES = ("text", "textarea", "number", "integer", "select", "bool", "date")
MAX_ZIP = 20 * 1024 * 1024

EVENTS = {
    "startup": "after all plugins are loaded — handler(api)",
    "item.before_save": "before an item is saved from the web app, an app or CSV import — raise PluginError to refuse",
    "item.saved": "after an item was created or changed",
    "item.deleted": "after an item was deleted",
    "sale.created": "after a sale was recorded (eBay sync, by hand, from an app or import)",
    "listings.synced": "after the eBay listings sync",
}
FILTERS = {
    "sale.net_profit": "(value: float, sale) → float — change the profit FlipDesk shows and reports for a sale",
    "inventory.query": "(query, params: dict) → query — narrow or extend the inventory list's database query",
    "item.title_suggestions": "(titles: list[str], item) → list[str] — suggested listing titles on the item page",
    "csv.inventory_row": "(row: dict, item) → dict — change a row of the inventory CSV export",
}


class PluginError(Exception):
    """Raise from a hook to stop the action; the message is shown to the user."""


# ====================================================================== fields
@dataclass
class Field:
    """A custom item field. Stored on the item as ``custom["<plugin>.<key>"]``."""
    key: str
    label: str
    type: str = "text"                      # text | textarea | number | integer | select | bool | date
    options: list[str] | None = None        # for select
    unit: Any = None                        # shown after the input, e.g. "in", "GB" — or a function returning it
    help: str | None = None
    placeholder: str | None = None
    required: bool = False
    list_column: bool = False               # show as a column in the inventory list
    searchable: bool = True                 # inventory search looks in this field
    width: str = "half"                     # half | full (form layout)

    def __post_init__(self):
        if not FIELD_KEY_RE.match(self.key):
            raise ValueError(f"field key {self.key!r}: use lowercase letters, digits and _")
        if self.type not in FIELD_TYPES:
            raise ValueError(f"field {self.key!r}: type must be one of {', '.join(FIELD_TYPES)}")
        if self.type == "select" and not self.options:
            raise ValueError(f"field {self.key!r}: select fields need options")
        if self.type == "textarea":
            self.width = "full"

    def unit_text(self) -> str:
        u = self.unit() if callable(self.unit) else self.unit
        return str(u) if u else ""


@dataclass
class FieldSection:
    plugin: str
    title: str
    fields: list[Field]
    description: str | None = None
    order: int = 50

    def full_key(self, f: Field) -> str:
        return f"{self.plugin}.{f.key}"


def coerce_value(f: Field, raw: Any) -> Any:
    """Form/API input → stored value (None = empty). Raises ValueError for bad input."""
    if raw is None:
        return None
    if f.type == "bool":
        if isinstance(raw, bool):
            return raw or None
        return True if str(raw).strip().lower() in ("1", "true", "yes", "on") else None
    s = str(raw).strip()
    if s == "":
        return None
    if f.type in ("number", "integer"):
        try:
            n = float(s.replace(",", ""))
        except ValueError:
            raise ValueError(f"{f.label}: enter a number") from None
        return int(n) if f.type == "integer" else n
    if f.type == "select" and s not in (f.options or []):
        raise ValueError(f"{f.label}: choose one of {', '.join(f.options or [])}")
    if f.type == "date":
        from .util import parse_date
        d = parse_date(s)
        if d is None:
            raise ValueError(f"{f.label}: enter a date")
        return d.isoformat()
    return s[:4000] if f.type == "textarea" else s[:500]


def display_value(f: Field, v: Any) -> str:
    if v in (None, ""):
        return ""
    if f.type == "bool":
        return "Yes" if v else ""
    if f.type == "number" and isinstance(v, (int, float)):
        v = f"{v:g}"
    u = f.unit_text()
    return f"{v} {u}" if u else str(v)


# ====================================================================== plugin + api
@dataclass
class Plugin:
    id: str
    name: str
    version: str
    path: Path
    source: str                               # bundled | installed
    description: str = ""
    author: str = ""
    homepage: str = ""
    min_flipdesk: str = ""
    requires: list[str] = field(default_factory=list)
    entry: str = "plugin.py"
    loaded: bool = False
    error: str | None = None
    module: Any = None
    api: "PluginAPI | None" = None

    @property
    def enabled(self) -> bool:
        return self.id in host.enabled_ids()


@dataclass
class _Reg:
    plugin: str
    fn: Callable
    order: int = 50
    extra: dict = field(default_factory=dict)


class PluginStore:
    """Per-plugin JSON key/value storage in the FlipDesk database."""

    def __init__(self, plugin_id: str):
        self.plugin = plugin_id

    def _q(self, db, key):
        from .models import PluginData
        return db.query(PluginData).filter_by(plugin=self.plugin, key=key)

    def get(self, key: str, default: Any = None, db=None) -> Any:
        from .db import SessionLocal
        own = db is None
        db = db or SessionLocal()
        try:
            row = self._q(db, key).first()
            return json.loads(row.value) if row and row.value is not None else default
        finally:
            if own:
                db.close()

    def set(self, key: str, value: Any, db=None) -> None:
        from .db import SessionLocal
        from .models import PluginData
        own = db is None
        db = db or SessionLocal()
        try:
            row = self._q(db, key).first()
            if row is None:
                row = PluginData(plugin=self.plugin, key=key[:255])
                db.add(row)
            row.value = json.dumps(value)
            if own:
                db.commit()
            else:
                db.flush()
        finally:
            if own:
                db.close()

    def delete(self, key: str, db=None) -> None:
        from .db import SessionLocal
        own = db is None
        db = db or SessionLocal()
        try:
            self._q(db, key).delete()
            if own:
                db.commit()
        finally:
            if own:
                db.close()


class PluginAPI:
    """What a plugin's ``register(api)`` receives. Everything is tied to the plugin and switches
    off together when an admin disables it."""

    def __init__(self, plugin: Plugin, h: "Host"):
        self._p = plugin
        self._h = h
        self.id = plugin.id
        self.name = plugin.name
        self.path = plugin.path
        self.log = logging.getLogger(f"flipdesk.plugin.{plugin.id}")
        self.store = PluginStore(plugin.id)
        self.Field = Field
        self.PluginError = PluginError
        self._router = None

    # ---------------------------------------------------------------- basics
    @property
    def data_dir(self) -> Path:
        """A folder for the plugin's own files (DATA_DIR/plugin-data/<id>), created on first use."""
        d = DATA_ROOT / self.id
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def web(self):
        """FlipDesk's web helpers: web.form(request) (parses the form and checks CSRF), web.redirect(url, request,
        flash_message), web.is_admin(request), web.current_user(request)."""
        from . import web
        return web

    @property
    def flipdesk_version(self) -> str:
        return config.APP_VERSION

    # ---------------------------------------------------------------- settings
    def setting(self, key: str, label: str, type: str = "str", default: Any = "", help: str = "",
                secret: bool = False, choices: list[str] | None = None) -> str:
        """Declare a setting shown on Settings → Plugins. type: str | text | int | float | bool | choice.
        Stored as PLUGIN_<ID>_<KEY> (so it can also come from an environment variable)."""
        from . import settings
        if not FIELD_KEY_RE.match(key):
            raise ValueError(f"setting key {key!r}: use lowercase letters, digits and _")
        full = self._h.setting_key(self.id, key)
        typ = f"choice:{','.join(choices)}" if (type == "choice" and choices) else type
        if typ == "text":
            typ = "str"
        settings.REGISTRY[full] = (("true" if default else "false") if isinstance(default, bool) else str(default),
                                   typ, secret, f"plugin:{self.id}", label, help)
        self._h._settings.setdefault(self.id, []).append(full)
        return full

    def get_setting(self, key: str):
        from . import settings
        return settings.get(self._h.setting_key(self.id, key))

    # ---------------------------------------------------------------- fields
    def item_fields(self, title: str, fields: list[Field], description: str | None = None, order: int = 50) -> None:
        """Add a section of custom fields to every item (form, detail page, list, search, CSV, apps)."""
        keys = [f.key for f in fields]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate field keys")
        self._h._sections.append(FieldSection(self.id, title, list(fields), description, order))

    def get(self, item, key: str, default: Any = None) -> Any:
        """This plugin's value for a field on an item."""
        v = item.custom.get(f"{self.id}.{key}")
        return default if v is None else v

    def values(self, item) -> dict:
        """All of this plugin's field values on an item, without the plugin prefix."""
        pre = self.id + "."
        return {k[len(pre):]: v for k, v in item.custom.items() if k.startswith(pre)}

    def set(self, item, key: str, value: Any) -> None:
        """Set one of this plugin's field values (validated like the form). Commit the session yourself."""
        f = self._h.field(f"{self.id}.{key}")
        if f is None:
            raise KeyError(f"{self.id} has no field {key!r}")
        c = item.custom
        c[f"{self.id}.{key}"] = coerce_value(f, value)
        item.custom = c

    # ---------------------------------------------------------------- hooks
    def on(self, event: str, fn: Callable | None = None, order: int = 50):
        """Run fn when an event happens (see EVENTS). Usable as a decorator: @api.on("item.saved")."""
        if event not in EVENTS:
            raise ValueError(f"unknown event {event!r}; events: {', '.join(EVENTS)}")

        def add(f):
            self._h._events.setdefault(event, []).append(_Reg(self.id, f, order))
            self._h._events[event].sort(key=lambda r: r.order)
            return f
        return add(fn) if fn else add

    def filter(self, name: str, fn: Callable | None = None, order: int = 50):
        """Transform a value (see FILTERS): fn(value, *args) must return the new value."""
        if name not in FILTERS:
            raise ValueError(f"unknown filter {name!r}; filters: {', '.join(FILTERS)}")

        def add(f):
            self._h._filters.setdefault(name, []).append(_Reg(self.id, f, order))
            self._h._filters[name].sort(key=lambda r: r.order)
            return f
        return add(fn) if fn else add

    # ---------------------------------------------------------------- UI
    def item_panel(self, fn: Callable | None = None, *, title: str | None = None, order: int = 50):
        """A card on the item page: fn(item, request, db) → HTML string (or None to hide it)."""
        def add(f):
            self._h._panels.append(_Reg(self.id, f, order, {"title": title}))
            return f
        return add(fn) if fn else add

    def dashboard_card(self, fn: Callable | None = None, *, title: str | None = None, order: int = 50):
        """A card on the dashboard: fn(request, db) → HTML string (or None)."""
        def add(f):
            self._h._cards.append(_Reg(self.id, f, order, {"title": title}))
            return f
        return add(fn) if fn else add

    def nav(self, label: str, path: str, icon: str = "box", admin: bool = False) -> None:
        """A menu entry (in the menu's Plugins group). path is usually under /plugins/<id>/."""
        self._h._nav.append(_Reg(self.id, lambda: None, 50, {"label": label, "path": path, "icon": icon, "admin": admin}))

    def router(self, admin: bool = False):
        """A FastAPI APIRouter mounted at /plugins/<id>. Signed-in users only (admins only with admin=True);
        it answers 404 while the plugin is disabled."""
        if self._router is None:
            from fastapi import APIRouter, Depends, HTTPException, Request

            pid = self.id

            def guard(request: Request):
                if not self._h.active(pid):
                    raise HTTPException(404, "Plugin disabled")
                if admin:
                    from .web import is_admin
                    if not is_admin(request):
                        raise HTTPException(403, "Admins only")
            guard.__annotations__ = {"request": Request}   # resolve now: Request is only imported locally here
            self._router = APIRouter(prefix=f"/plugins/{pid}", dependencies=[Depends(guard)])
            self._h._routers.append((pid, self._router))
        return self._router

    def render(self, request, template: str, ctx: dict | None = None, status_code: int = 200):
        """Render templates/<template> from the plugin's folder inside FlipDesk's page layout
        (extend "base.html" and fill {% block content %})."""
        from .web import render
        return render(request, f"plugins/{self.id}/{template}", ctx or {}, status_code)

    def job(self, fn: Callable, *, minutes: int | None = None, hours: int | None = None, name: str | None = None) -> None:
        """Run fn(db) on a schedule while the plugin is enabled."""
        if not (minutes or hours):
            raise ValueError("give minutes= or hours=")
        self._h._jobs.append(_Reg(self.id, fn, 50, {"minutes": minutes or 0, "hours": hours or 0,
                                                    "name": name or getattr(fn, "__name__", "job")}))

    def url(self, path: str = "") -> str:
        return f"/plugins/{self.id}/{path.lstrip('/')}"

    def notify(self, title: str, body: str = "", link: str | None = None, push: bool = True, db=None) -> None:
        """Add an alert (bell menu) and, with push=True, send it to the alert channels set up in Settings."""
        from .db import SessionLocal
        from .services import notify
        own = db is None
        db = db or SessionLocal()
        try:
            notify.send(db, f"plugin:{self.id}", title, body, link, push=push)
        finally:
            if own:
                db.close()

    def timeline(self, item, text: str, db) -> None:
        """Add an entry to the item's product timeline (commit the session yourself)."""
        from .services.sync import add_event
        add_event(db, item, self.id, text[:2000])

    def csrf_input(self, request) -> str:
        """The hidden CSRF input to put in any <form method="post"> your panels or pages output."""
        from markupsafe import escape

        from .web import csrf_token
        return f'<input type="hidden" name="_csrf" value="{escape(csrf_token(request))}">'


# ====================================================================== host
class Host:
    def __init__(self):
        self.plugins: dict[str, Plugin] = {}
        self._sections: list[FieldSection] = []
        self._events: dict[str, list[_Reg]] = {}
        self._filters: dict[str, list[_Reg]] = {}
        self._panels: list[_Reg] = []
        self._cards: list[_Reg] = []
        self._nav: list[_Reg] = []
        self._jobs: list[_Reg] = []
        self._routers: list[tuple[str, Any]] = []
        self._settings: dict[str, list[str]] = {}
        self._app = None
        self.errors: dict[str, str] = {}     # last runtime error per plugin

    # ---------------------------------------------------------------- state
    @staticmethod
    def setting_key(pid: str, key: str) -> str:
        return f"PLUGIN_{pid.upper()}_{key.upper()}"

    def enabled_ids(self) -> set[str]:
        from . import settings
        v = settings.get("PLUGINS_ENABLED")
        return {str(x) for x in v} if isinstance(v, list) else set()

    def active(self, pid: str) -> bool:
        p = self.plugins.get(pid)
        return bool(p and p.loaded and pid in self.enabled_ids())

    def _live(self, regs):
        en = self.enabled_ids()
        return [r for r in regs if r.plugin in en and self.plugins.get(r.plugin) and self.plugins[r.plugin].loaded]

    # ---------------------------------------------------------------- discovery & loading
    def discover(self) -> None:
        found: dict[str, Plugin] = {}
        for base, source in ((BUNDLED_DIR, "bundled"), (INSTALLED_DIR, "installed")):
            if not base.is_dir():
                continue
            for d in sorted(base.iterdir()):
                if not (d / "plugin.toml").is_file():
                    continue
                try:
                    p = self._read_manifest(d, source)
                except Exception as exc:  # bad manifest: list it with the error
                    p = Plugin(id=d.name, name=d.name, version="?", path=d, source=source, error=f"plugin.toml: {exc}")
                old = self.plugins.get(p.id)
                if old and old.loaded and old.path == p.path:
                    p = old                       # keep the loaded instance
                found[p.id] = p                   # an installed copy overrides a bundled one
        for pid, old in self.plugins.items():    # keep loaded plugins whose folder vanished until restart
            if pid not in found and old.loaded:
                found[pid] = old
        self.plugins = found

    @staticmethod
    def _read_manifest(d: Path, source: str) -> Plugin:
        m = tomllib.loads((d / "plugin.toml").read_text())
        meta = m.get("plugin", m)
        pid = str(meta.get("id") or "")
        if not ID_RE.match(pid):
            raise ValueError("id must be 2–40 lowercase letters, digits or _ and start with a letter")
        if d.name != pid:
            raise ValueError(f"folder name ({d.name}) must match the plugin id ({pid})")
        return Plugin(id=pid, name=str(meta.get("name") or pid), version=str(meta.get("version") or "0.0.0"),
                      path=d, source=source, description=str(meta.get("description") or ""),
                      author=str(meta.get("author") or ""), homepage=str(meta.get("homepage") or ""),
                      min_flipdesk=str(meta.get("min_flipdesk") or ""),
                      requires=list(meta.get("requires") or []), entry=str(meta.get("entry") or "plugin.py"))

    def startup(self, app=None) -> None:
        """Called once when FlipDesk starts: discover plugins and load the enabled ones."""
        if app is not None:
            self._app = app
        self.discover()
        for pid in sorted(self.enabled_ids()):
            if pid in self.plugins:
                self.load(pid)
        self.emit("startup")

    def load(self, pid: str) -> bool:
        p = self.plugins.get(pid)
        if p is None:
            return False
        if p.loaded:
            return True
        if p.error and p.error.startswith("plugin.toml"):
            return False
        if p.min_flipdesk and _vt(config.APP_VERSION) < _vt(p.min_flipdesk):
            p.error = f"needs FlipDesk {p.min_flipdesk} or newer"
            return False
        p.error = None
        try:
            for req in p.requires:      # python modules the plugin needs, e.g. "openai"
                mod = re.split(r"[<>=!~ \[]", req, maxsplit=1)[0]
                if mod and importlib.util.find_spec(mod.replace("-", "_")) is None:
                    raise ImportError(f"needs the Python package {req!r}, which isn't installed")
            entry = p.path / p.entry
            if not entry.is_file():
                entry = p.path / "__init__.py"
            if "flipdesk_plugins" not in sys.modules:
                pkg = types.ModuleType("flipdesk_plugins")
                pkg.__path__ = []
                sys.modules["flipdesk_plugins"] = pkg
            name = f"flipdesk_plugins.{pid}"
            spec = importlib.util.spec_from_file_location(name, entry, submodule_search_locations=[str(p.path)])
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            if not callable(getattr(mod, "register", None)):
                raise AttributeError("the plugin has no register(api) function")
            api = PluginAPI(p, self)
            mod.register(api)
            p.module, p.api, p.loaded = mod, api, True
        except Exception as exc:
            self._purge(pid)
            sys.modules.pop(f"flipdesk_plugins.{pid}", None)
            p.error = f"{type(exc).__name__}: {exc}"
            log.error("plugin %s failed to load:\n%s", pid, traceback.format_exc())
            return False
        self._mount(pid)
        from .services import scheduler
        scheduler.add_plugin_jobs(pid)
        log.info("plugin %s %s loaded", pid, p.version)
        return True

    def _purge(self, pid: str) -> None:
        self._sections = [s for s in self._sections if s.plugin != pid]
        for d in (self._events, self._filters):
            for k in list(d):
                d[k] = [r for r in d[k] if r.plugin != pid]
        for name in ("_panels", "_cards", "_nav", "_jobs"):
            setattr(self, name, [r for r in getattr(self, name) if r.plugin != pid])
        self._routers = [(i, r) for i, r in self._routers if i != pid]
        from . import settings
        for key in self._settings.pop(pid, []):
            settings.REGISTRY.pop(key, None)

    def _mount(self, pid: str) -> None:
        if self._app is None:
            return
        for i, r in self._routers:
            if i == pid and not getattr(r, "_fd_mounted", False):
                self._app.include_router(r)
                r._fd_mounted = True

    def set_enabled(self, db, pid: str, on: bool) -> tuple[bool, str]:
        from . import settings
        ids = self.enabled_ids()
        if on:
            ids.add(pid)
        else:
            ids.discard(pid)
        settings.set_one(db, "PLUGINS_ENABLED", json.dumps(sorted(ids)))
        if on and not self.load(pid):
            ids.discard(pid)
            settings.set_one(db, "PLUGINS_ENABLED", json.dumps(sorted(ids)))
            return False, self.plugins[pid].error or "failed to load"
        if on:
            self.emit_one(pid, "startup")
        return True, ""

    # ---------------------------------------------------------------- calling plugins
    def _call(self, reg: _Reg, *args, **kw):
        try:
            return reg.fn(*args, **kw)
        except PluginError:
            raise
        except Exception as exc:
            self.errors[reg.plugin] = f"{type(exc).__name__}: {exc}"
            log.error("plugin %s: %s", reg.plugin, traceback.format_exc())
            return None

    def emit(self, event: str, *args, **kw) -> None:
        """Run every enabled plugin's handlers for an event. PluginError propagates (to refuse an action);
        any other exception is logged and shown on the Plugins page, and FlipDesk carries on."""
        for reg in self._live(self._events.get(event, [])):
            if event == "startup":
                self._call(reg, self.plugins[reg.plugin].api)
            else:
                self._call(reg, *args, **kw)

    def emit_one(self, pid: str, event: str) -> None:
        for reg in self._events.get(event, []):
            if reg.plugin == pid:
                self._call(reg, self.plugins[pid].api)

    def has_filter(self, name: str) -> bool:
        return bool(self._filters.get(name)) and bool(self._live(self._filters[name]))

    def apply_filter(self, name: str, value, *args):
        for reg in self._live(self._filters.get(name, [])):
            try:
                out = reg.fn(value, *args)
            except Exception as exc:
                self.errors[reg.plugin] = f"{name}: {type(exc).__name__}: {exc}"
                log.error("plugin %s filter %s: %s", reg.plugin, name, traceback.format_exc())
                continue
            value = out
        return value

    # ---------------------------------------------------------------- fields
    def sections(self) -> list[FieldSection]:
        en = self.enabled_ids()
        return sorted([s for s in self._sections if s.plugin in en and self.plugins.get(s.plugin)
                       and self.plugins[s.plugin].loaded], key=lambda s: (s.order, s.title))

    def all_fields(self) -> list[tuple[str, Field, FieldSection]]:
        return [(s.full_key(f), f, s) for s in self.sections() for f in s.fields]

    def field(self, full_key: str) -> Field | None:
        pid, _, key = full_key.partition(".")
        for s in self._sections:
            if s.plugin == pid:
                for f in s.fields:
                    if f.key == key:
                        return f
        return None

    def list_columns(self) -> list[tuple[str, Field]]:
        return [(k, f) for k, f, _ in self.all_fields() if f.list_column]

    def read_form(self, item, form) -> list[str]:
        """Apply posted custom field values (inputs named cf__<plugin>__<key>) to the item; returns errors."""
        values, errors = item.custom, []
        for full, f, _ in self.all_fields():
            name = "cf__" + full.replace(".", "__")
            if f.type == "bool":
                raw = "on" if form.get(name) == "on" else None
            else:
                if name not in form:
                    continue
                raw = form.get(name)
            try:
                v = coerce_value(f, raw)
            except ValueError as exc:
                errors.append(str(exc))
                continue
            if v is None and f.required:
                errors.append(f"{f.label} is required")
                continue
            values[full] = v
        item.custom = values
        return errors

    def clean_custom(self, data: Any, current: dict | None = None) -> dict:
        """Validate a whole custom-values dict from the apps API / CSV. Unknown keys are kept as plain
        text (they may belong to a plugin that's switched off)."""
        if not isinstance(data, dict):
            raise ValueError("custom must be an object")
        out = dict(current or {})
        for k, v in list(data.items())[:200]:
            k = str(k)[:90]
            f = self.field(k)
            if f is not None:
                out[k] = coerce_value(f, v)
            elif isinstance(v, (str, int, float, bool)) or v is None:
                out[k] = v if not isinstance(v, str) else v[:4000]
        return {k: v for k, v in out.items() if v not in (None, "")}

    # ---------------------------------------------------------------- UI pieces
    def panels(self, item, request, db) -> list[dict]:
        from markupsafe import Markup
        out = []
        for reg in sorted(self._live(self._panels), key=lambda r: r.order):
            html = self._call(reg, item, request, db)
            if html:
                out.append({"plugin": reg.plugin, "title": reg.extra.get("title"), "html": Markup(html)})
        return out

    def cards(self, request, db) -> list[dict]:
        from markupsafe import Markup
        out = []
        for reg in sorted(self._live(self._cards), key=lambda r: r.order):
            html = self._call(reg, request, db)
            if html:
                out.append({"plugin": reg.plugin, "title": reg.extra.get("title"), "html": Markup(html)})
        return out

    def nav_entries(self, admin: bool) -> list[dict]:
        return [r.extra for r in self._live(self._nav) if admin or not r.extra.get("admin")]

    def title_suggestions(self, item) -> list[str]:
        if not self.has_filter("item.title_suggestions"):
            return []
        out = self.apply_filter("item.title_suggestions", [], item) or []
        seen, uniq = set(), []
        for t in out:
            t = re.sub(r"\s+", " ", str(t or "")).strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                uniq.append(t)
        return uniq

    def jobs(self, pid: str | None = None) -> list[_Reg]:
        return [r for r in self._jobs if pid is None or r.plugin == pid]

    def settings_of(self, pid: str) -> list[str]:
        return self._settings.get(pid, [])

    def meta_fields(self) -> list[dict]:
        """Field definitions for the apps API (/api/v1/meta → custom_fields)."""
        return [{"plugin": s.plugin, "title": s.title, "description": s.description,
                 "fields": [{"key": s.full_key(f), "label": f.label, "type": f.type, "options": f.options,
                             "unit": f.unit_text() or None, "help": f.help, "placeholder": f.placeholder, "required": f.required,
                             "list_column": f.list_column, "width": f.width} for f in s.fields]}
                for s in self.sections()]

    # ---------------------------------------------------------------- install / remove
    def install_zip(self, data: bytes) -> str:
        """Install (or replace) a plugin from a .zip into CONFIG_DIR/plugins. Returns its id."""
        if len(data) > MAX_ZIP:
            raise ValueError("the file is larger than 20 MB")
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise ValueError("that isn't a .zip file") from None
        names = [n for n in z.namelist() if not n.endswith("/")]
        manifests = [n for n in names if n == "plugin.toml" or (n.count("/") == 1 and n.endswith("/plugin.toml"))]
        if len(manifests) != 1:
            raise ValueError("the zip must contain plugin.toml at its top level or in one top folder")
        prefix = manifests[0][: -len("plugin.toml")]
        tmp_meta = tomllib.loads(z.read(manifests[0]).decode())
        pid = str(tmp_meta.get("plugin", tmp_meta).get("id") or "")
        if not ID_RE.match(pid):
            raise ValueError("plugin.toml: id must be 2–40 lowercase letters, digits or _")
        INSTALLED_DIR.mkdir(parents=True, exist_ok=True)
        dest = INSTALLED_DIR / pid
        staging = INSTALLED_DIR / f".{pid}.new"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir()
        root = staging.resolve()
        for n in names:
            if not n.startswith(prefix):
                continue
            rel = n[len(prefix):]
            target = (staging / rel).resolve()
            if not str(target).startswith(str(root) + "/") or ".." in Path(rel).parts:
                shutil.rmtree(staging, ignore_errors=True)
                raise ValueError(f"unsafe path in zip: {n}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(n))
        self._read_manifest_tmp(staging, pid)
        shutil.rmtree(dest, ignore_errors=True)
        staging.rename(dest)
        self.discover()
        return pid

    def _read_manifest_tmp(self, d: Path, pid: str) -> None:
        m = tomllib.loads((d / "plugin.toml").read_text())
        meta = m.get("plugin", m)
        if str(meta.get("id")) != pid:
            raise ValueError("plugin.toml changed while installing")

    def uninstall(self, pid: str) -> None:
        p = self.plugins.get(pid)
        if p is None or p.source != "installed":
            raise ValueError("only plugins you installed can be removed (bundled ones can be disabled)")
        shutil.rmtree(p.path, ignore_errors=True)
        if not p.loaded:
            self.plugins.pop(pid, None)
        self.discover()


def _vt(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.findall(r"\d+", v)[:3])


host = Host()
