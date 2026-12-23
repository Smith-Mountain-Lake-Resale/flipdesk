# Writing FlipDesk plugins

Plugins extend the FlipDesk server without changing its code. A plugin is a folder with a small manifest and some Python. It can:

| Add or change | How |
|---|---|
| **Item fields**: sizes, specs, anything. They appear in the item form, the item page, inventory list columns, search, CSV import and export, and the Windows and Android apps. | `api.item_fields()` |
| **Validation and clean-up** when an item is saved from the web, an app or a CSV import, including refusing the save | `@api.on("item.before_save")` |
| **Reactions** to things that happen: item saved or deleted, sale recorded, listings synced | `@api.on(...)` |
| **Numbers FlipDesk calculates**: sale profit, the inventory list query, CSV rows, title suggestions | `@api.filter(...)` |
| **Cards** on the item page and the dashboard | `@api.item_panel`, `@api.dashboard_card` |
| **Pages of its own**, with menu entries, forms, JSON endpoints and static files | `api.router()`, `api.nav()`, `api.render()` |
| **Settings** on Settings → Plugins, including encrypted secrets such as API keys | `api.setting()` |
| **Scheduled jobs** | `api.job()` |
| **Its own storage**: key/value data in the database and a folder for files | `api.store`, `api.data_dir` |
| **Alerts** and **item timeline entries** | `api.notify()`, `api.timeline()` |

FlipDesk ships with three plugins that use most of this. They're good starting points:

* **Clothing & shoes** (`plugins/clothing`): department, type, tagged size, size type, color, material, measurements in inches or cm, flaws. It also writes a measurement block for your listing, suggests titles, and adds a *Sizes in stock* page.
* **Computers & parts** (`plugins/computers`): CPU, cores, clock, RAM size and type, storage, GPU, screen, OS, battery, serial, lock checks and testing status. It tidies CPU names (`i7 8650u` → `Intel Core i7-8650U`), builds a spec sheet and titles, and adds a dashboard card plus an inventory filter for machines that still need testing.
* **ChatGPT listing assistant** (`plugins/chatgpt`): writes titles and descriptions from the item's details and photo, and fills empty fields from the photo. It works with the OpenAI API or any OpenAI-compatible server, such as Ollama.

> **Security.** A plugin runs inside the FlipDesk server process with the same rights as FlipDesk. It can read and change all your data, use your eBay connection, and reach the network and the file system. Install only plugins you wrote or trust, the same as installing any program. Only admins can install or turn on plugins.

---

## Contents

1. [Quick start](#1-quick-start)
2. [Folder layout and `plugin.toml`](#2-folder-layout-and-plugintoml)
3. [Where plugins live, turning them on, and the lifecycle](#3-where-plugins-live-turning-them-on-and-the-lifecycle)
4. [The `api` object](#4-the-api-object)
5. [Item fields](#5-item-fields)
6. [Settings](#6-settings)
7. [Events](#7-events)
8. [Filters](#8-filters)
9. [Item panels, dashboard cards and menu entries](#9-item-panels-dashboard-cards-and-menu-entries)
10. [Pages, forms and JSON endpoints](#10-pages-forms-and-json-endpoints)
11. [Scheduled jobs](#11-scheduled-jobs)
12. [Storage, alerts and the item timeline](#12-storage-alerts-and-the-item-timeline)
13. [Working with FlipDesk's data](#13-working-with-flipdesks-data)
14. [The Windows and Android apps](#14-the-windows-and-android-apps)
15. [Python packages](#15-python-packages)
16. [Packaging and installing](#16-packaging-and-installing)
17. [Testing](#17-testing)
18. [Debugging and common mistakes](#18-debugging-and-common-mistakes)
19. [Compatibility](#19-compatibility)
20. [The sample plugins, explained](#20-the-sample-plugins-explained)

---

## 1. Quick start

Make a folder named after your plugin's id, here `vinyl`, with two files.

`vinyl/plugin.toml`

```toml
[plugin]
id = "vinyl"
name = "Vinyl records"
version = "1.0.0"
description = "Grading and pressing details for records."
author = "You"
min_flipdesk = "1.9.0"
```

`vinyl/plugin.py`

```python
GRADES = ["M", "NM", "VG+", "VG", "G+", "G", "F", "P"]


def register(api):
    F = api.Field
    api.item_fields("Record", [
        F("artist", "Artist", list_column=True),
        F("label", "Label"),
        F("catalog", "Catalog number"),
        F("year", "Year", "integer"),
        F("media", "Media grade", "select", options=GRADES, list_column=True),
        F("sleeve", "Sleeve grade", "select", options=GRADES),
        F("speed", "Speed", "select", options=["33⅓", "45", "78"]),
    ])

    @api.on("item.before_save")
    def check(item, db, source):
        year = api.get(item, "year")
        if year is not None and not 1890 <= year <= 2100:
            raise api.PluginError("Year looks wrong.")

    @api.filter("item.title_suggestions")
    def title(out, item):
        v = api.values(item)
        if v.get("artist"):
            out.append(" ".join(str(x) for x in [v["artist"], item.title, v.get("label"), v.get("catalog"),
                                                  v.get("year"), "LP", v.get("media")] if x))
        return out
```

Put the folder in your config folder's `plugins/` directory:

| FlipDesk runs as… | Put the folder in |
|---|---|
| Docker | the `/config` volume → `/config/plugins/vinyl/` |
| Windows server | `C:\ProgramData\FlipDesk Server\config\plugins\vinyl\` |
| From source | `$CONFIG_DIR/plugins/vinyl/`, or the repo's `plugins/` folder while you develop |

Or zip the folder and upload it on **Settings → Plugins → Add a plugin**.

Then open **Settings → Plugins** and click **Turn on**. A *Record* section now appears when you add or edit an item. The artist and media grade show as columns in the inventory list, every field is searchable, and the item page offers your title.

---

## 2. Folder layout and `plugin.toml`

```
vinyl/
├── plugin.toml          required: the manifest
├── plugin.py            required: defines register(api)  (or __init__.py, or the file named in `entry`)
├── helpers.py           optional: your own modules — import them with `from . import helpers`
├── templates/           optional: Jinja2 templates for api.render()
│   └── report.html
└── static/              optional: files served at /plugins/<id>/static/…
    └── vinyl.css
```

### Manifest keys

The keys go under a `[plugin]` table. They may also sit at the top level of the file.

| Key | Required | Meaning |
|---|---|---|
| `id` | yes | 2–40 characters: lowercase letters, digits and `_`, starting with a letter. **It must match the folder name.** It namespaces your fields (`vinyl.artist`), settings (`PLUGIN_VINYL_*`), routes (`/plugins/vinyl/…`) and storage. Never change it after people use your plugin. |
| `name` | | Display name. Defaults to the id. |
| `version` | | Your plugin's version, shown on Settings → Plugins and in the apps API. |
| `description` | | One or two sentences for Settings → Plugins. |
| `author`, `homepage` | | Shown on Settings → Plugins. |
| `min_flipdesk` | | The oldest FlipDesk version your plugin supports, e.g. `"1.9.0"`. Older servers refuse to load it and say why. |
| `requires` | | Python packages the plugin imports, e.g. `["httpx"]`. FlipDesk checks they are importable before loading and shows a clear error if not. See [§15](#15-python-packages). |
| `entry` | | The file that defines `register(api)`. Defaults to `plugin.py`, falling back to `__init__.py`. |

Your code is imported as the module `flipdesk_plugins.<id>`. Relative imports of your own files work (`from . import helpers`). You can import FlipDesk's own modules as `app.…`; see [§13](#13-working-with-flipdesks-data).

---

## 3. Where plugins live, turning them on, and the lifecycle

**Two places.** FlipDesk looks for plugin folders in:

1. `plugins/` next to the `app/` folder of the FlipDesk install. These are the **bundled** plugins: `/app/plugins` in the Docker image, `plugins\` in the Windows server's install folder.
2. `CONFIG_DIR/plugins`. These are plugins **you installed**, by upload or by copying a folder. They survive updates because they live with your config. If an installed plugin has the same id as a bundled one, the installed copy wins. That's how you customise a bundled plugin: copy its folder into `CONFIG_DIR/plugins` and edit it.

**Turning on.** Every plugin starts off. An admin turns it on in **Settings → Plugins**. The list of turned-on plugins is stored in the `PLUGINS_ENABLED` setting (a JSON list of ids). You can also set it as an environment variable or in `config.yml`, e.g. `PLUGINS_ENABLED='["clothing","chatgpt"]'`; the page then shows it as locked.

**Lifecycle.**

| When | What happens |
|---|---|
| FlipDesk starts | It finds every plugin folder and loads the turned-on plugins in alphabetical order of id: it imports the module and calls `register(api)`. Then every `startup` event handler runs. |
| An admin clicks **Turn on** | The plugin loads at once: no restart. Its fields, routes, jobs and menu entries appear, and its `startup` handlers run. |
| An admin clicks **Turn off** | Everything it registered stops at once: fields, hooks, filters, panels, cards, menu entries and jobs. Its pages answer 404. **Values it saved on items are kept**, so turning it back on brings them back. The module stays imported until the next restart. |
| `register()` raises, or the manifest is broken | The plugin isn't loaded and stays off. Settings → Plugins shows the error, and FlipDesk carries on. |
| You change a loaded plugin's code | Restart FlipDesk. Python can't safely swap a loaded module, so uploading a new version of a loaded plugin installs the files but keeps the running version until the restart. |

Register everything **inside `register(api)`**: fields, hooks, routes and jobs. Don't do slow work there, such as network calls, because it delays startup. Use a `startup` event or a job for that.

---

## 4. The `api` object

`register(api)` receives a `PluginAPI` bound to your plugin. Keep a reference to it in closures, as the examples do.

### Attributes

| Name | What it is |
|---|---|
| `api.id`, `api.name` | Your plugin's id and display name. |
| `api.path` | `pathlib.Path` of your plugin folder. |
| `api.log` | A `logging.Logger` named `flipdesk.plugin.<id>`. Its output goes to the FlipDesk log. |
| `api.Field` | The field class (see [§5](#5-item-fields)). |
| `api.PluginError` | Raise it to stop an action with a message the user sees (see [§7](#7-events)). |
| `api.store` | Your key/value store in the database ([§12](#12-storage-alerts-and-the-item-timeline)). |
| `api.data_dir` | `DATA_DIR/plugin-data/<id>/`, created on first use, for files you keep (cached data, exports). |
| `api.web` | FlipDesk's web helpers: `form(request)`, `redirect(url, request, message, kind)`, `is_admin(request)`, `current_user(request)` ([§10](#10-pages-forms-and-json-endpoints)). |
| `api.flipdesk_version` | The running FlipDesk version, e.g. `"1.9.0"`. |

### Methods

| Method | Section |
|---|---|
| `api.item_fields(title, fields, description=None, order=50)` | [§5](#5-item-fields) |
| `api.get(item, key, default=None)` · `api.values(item)` · `api.set(item, key, value)` | [§5](#5-item-fields) |
| `api.setting(key, label, type="str", default="", help="", secret=False, choices=None)` · `api.get_setting(key)` | [§6](#6-settings) |
| `api.on(event, fn=None, order=50)` | [§7](#7-events) |
| `api.filter(name, fn=None, order=50)` | [§8](#8-filters) |
| `api.item_panel(fn=None, *, title=None, order=50)` · `api.dashboard_card(fn=None, *, title=None, order=50)` · `api.nav(label, path, icon="box", admin=False)` · `api.csrf_input(request)` | [§9](#9-item-panels-dashboard-cards-and-menu-entries) |
| `api.router(admin=False)` · `api.render(request, template, ctx=None, status_code=200)` · `api.url(path="")` | [§10](#10-pages-forms-and-json-endpoints) |
| `api.job(fn, *, minutes=None, hours=None, name=None)` | [§11](#11-scheduled-jobs) |
| `api.notify(title, body="", link=None, push=True, db=None)` · `api.timeline(item, text, db)` | [§12](#12-storage-alerts-and-the-item-timeline) |

`api.on`, `api.filter`, `api.item_panel` and `api.dashboard_card` work both as decorators (`@api.on("item.saved")`) and as plain calls (`api.on("item.saved", handler)`). `order` sets the running order against other plugins: lower runs first, and the default is 50.

---

## 5. Item fields

```python
api.item_fields("Computer specs", [
    api.Field("cpu", "Processor", placeholder="Intel Core i5-8350U", list_column=True),
    api.Field("ram_gb", "RAM", "integer", unit="GB"),
    api.Field("os", "Operating system", "select", options=["Windows 11 Pro", "ChromeOS", "No OS"]),
    api.Field("touch", "Touchscreen", "bool"),
    api.Field("notes", "Test notes", "textarea"),
], description="Optional text under the section title.", order=30)
```

Each call adds one **section**: a card with a title on the item form and the item page. One plugin may add several sections. Sections are sorted by `order` and then by title. When more than one plugin adds fields, the form folds away the sections an item doesn't use yet, so a clothing item doesn't show a wall of computer fields.

### `Field(key, label, type="text", …)`

| Argument | Meaning |
|---|---|
| `key` | Lowercase letters, digits and `_`, up to 40 characters, unique within your plugin. It's stored as `"<plugin id>.<key>"`. **Don't rename keys once in use**, because values are saved under them. |
| `label` | What people see. |
| `type` | `text` (500 characters max) · `textarea` (4000 characters, full width) · `number` (decimal) · `integer` · `select` (needs `options`) · `bool` (checkbox) · `date` (stored as `YYYY-MM-DD`). |
| `options` | The list of choices for `select`. A value outside the list is refused everywhere: form, CSV and apps. |
| `unit` | Shown after the input and the value: `"in"`, `"GB"`, `"%"`. It can be a **function** returning the unit, evaluated each time. The clothing plugin uses that to follow its in/cm setting live. |
| `help`, `placeholder` | The hint under the input, and the greyed example inside it. |
| `required` | The item can't be saved without a value. Use this sparingly: it applies to *every* item while the plugin is on. |
| `list_column` | Show the field as a column in the inventory list. |
| `searchable` | Default `True`: the inventory search matches the value. |
| `width` | `"half"` (default, one grid cell) or `"full"` (a whole row). |

### How values are stored

All plugin values for an item live in one JSON object, `item.custom`, keyed by `"<plugin>.<field>"`:

```json
{"clothing.size": "M", "clothing.pit_to_pit": 21.5, "clothing.nwt": true, "computers.ram_gb": 16}
```

* Values are typed: numbers are numbers, `bool` is `true`, dates are ISO strings. Empty values are removed rather than stored, and an unticked `bool` is removed too.
* `item.custom` returns a **copy**. To change values, assign a whole new dict (`item.custom = {...}`) or use `api.set()`.
* Values of a plugin that's turned off, or of a field you removed from your plugin, are **kept**. They come back if the field does, and they're included in CSV exports and the apps API.
* Under the hood the dict is stored in the `items.custom_json` text column as compact JSON with sorted keys, e.g. `{"clothing.size":"M"}`. You can filter on it in SQL with `LIKE`, as the computers plugin does:
  `Item.custom_json.like('%"computers.tested":"Untested"%')`.

### Reading and writing in code

```python
api.get(item, "ram_gb")          # 16, or None
api.get(item, "ram_gb", 0)       # with a default
api.values(item)                 # {"ram_gb": 16, "cpu": "…"}: this plugin's values, without the prefix
api.set(item, "cpu", "Intel Core i7-8650U")   # validated like the form. Commit the session yourself.
item.custom                      # every plugin's values, with prefixes
```

To read another plugin's value, use the full key: `item.custom.get("clothing.size")`.

### Where fields show up

| Place | Behaviour |
|---|---|
| Item form (add and edit) | One card per section. Values are checked against the type and options. On a bad value the form comes back with the message, the user's input is kept, and nothing is saved. |
| Item page | One card per section, showing only the fields that have values, with their units. |
| Inventory list | One column per `list_column=True` field. |
| Search | The inventory search box matches field values. |
| CSV export (inventory) | One column per field, headed with the full key (`clothing.size`). |
| CSV import (inventory) | A column is matched to a field by its full key (`clothing.size`), the key with `_` (`clothing_size`), the label (`Tagged size`) or the bare key (`size`). Bad values are reported per row. |
| Apps API and the Windows/Android apps | See [§14](#14-the-windows-and-android-apps). |

---

## 6. Settings

```python
api.setting("api_key", "API key", secret=True, help="Stored encrypted.")
api.setting("units", "Units", type="choice", choices=["in", "cm"], default="in")
api.setting("auto", "Do it automatically", type="bool", default=False)
api.setting("limit", "Daily limit", type="int", default=10)

api.get_setting("units")        # "in"   (typed: bool → True/False, int → int, float → float)
```

| Argument | Meaning |
|---|---|
| `key` | Lowercase letters, digits and `_`. |
| `type` | `str` (default) · `text` (same as `str`) · `int` · `float` · `bool` · `choice` (with `choices=[…]`) · `json`. |
| `default` | Used until someone saves a value. |
| `secret` | Encrypted in the database with FlipDesk's secret key, and never shown again: the page shows "saved — leave blank to keep". |
| `help` | The hint under the input. |

The settings appear under your plugin on **Settings → Plugins** (admins only). Each is stored as `PLUGIN_<ID>_<KEY>`, for example `PLUGIN_CHATGPT_API_KEY`. Like every FlipDesk setting, it can come from an **environment variable** or `config.yml`, which then wins and locks the field. That's handy for keeping keys out of the database:

```yaml
# docker-compose.yml
environment:
  PLUGIN_CHATGPT_API_KEY: sk-…
```

`api.get_setting()` reads through a short cache, so changes apply within seconds and without a restart.

---

## 7. Events

```python
@api.on("sale.created")
def sold(sale, db):
    api.log.info("sold %s for %.2f", sale.title, sale.sale_price)
```

| Event | Handler arguments | When |
|---|---|---|
| `startup` | `(api)` | Once after FlipDesk loads all plugins, and when an admin turns your plugin on. |
| `item.before_save` | `(item, db, source)` | Before an item is saved. `source` is `"web"` (item form), `"app"` (Windows/Android sync), `"import"` (CSV) or `"plugin"` (another plugin, such as ChatGPT filling fields). Change `item` freely, or **raise `api.PluginError("message")` to refuse the save**. |
| `item.saved` | `(item, db, created)` | After an item was created (`created=True`) or changed, from the web, an app or an import. |
| `item.deleted` | `(item_id, db)` | After an item was deleted from the web. |
| `sale.created` | `(sale, db)` | After a new sale was recorded: eBay order sync, a manual sale on the web, an app, or a CSV import. |
| `listings.synced` | `(db)` | After the eBay listings sync finished. |

**Rules.**

* `db` is FlipDesk's SQLAlchemy session. For `item.before_save` it's mid-transaction: change objects and **don't commit**, because FlipDesk commits. For the other events FlipDesk has already committed. If you change something there, call `db.commit()` yourself.
* Raising **`PluginError`** in `item.before_save` refuses the save with your message:
  * on the web form, the form comes back with the message;
  * in the apps, the change is rejected and shown as "not synced";
  * in a CSV import, the row is reported as an error.
* Raising **any other exception** is caught: FlipDesk logs it with a traceback and shows "Last error: …" on Settings → Plugins. The action still goes through and other plugins still run. A broken plugin never stops someone from saving an item or recording a sale.
* Handlers run synchronously in the request. Keep them quick. Hand slow work, such as calling an outside API, to a job ([§11](#11-scheduled-jobs)) or to the user's click ([§10](#10-pages-forms-and-json-endpoints)).

---

## 8. Filters

A filter receives a value and returns it, changed or not. Filters from several plugins run in a chain in `order`.

```python
@api.filter("sale.net_profit")
def minus_packaging(value, sale):
    return round(value - 0.35, 2)        # every sale costs 35¢ of packaging
```

| Filter | Signature | Use it to |
|---|---|---|
| `sale.net_profit` | `(value: float, sale) → float` | Change the profit FlipDesk shows and reports for a sale: sales lists, item pages, dashboard, reports and CSV. **This changes your books**, so use it deliberately. |
| `inventory.query` | `(query, params: dict) → query` | Narrow or extend the inventory list's SQLAlchemy query. `params` holds the page's URL parameters, so you can add filters like `/inventory?computers=untested`. |
| `item.title_suggestions` | `(titles: list[str], item) → list[str]` | Add title ideas to the item page's *Title ideas* card. Append to the list and return it. FlipDesk removes duplicates and shows the length against eBay's 80-character limit. |
| `csv.inventory_row` | `(row: dict, item) → dict` | Change a row of the inventory CSV export. New keys become new columns. |

If a filter raises, it is skipped: the value passes through unchanged and the error is logged and shown on Settings → Plugins.

---

## 9. Item panels, dashboard cards and menu entries

```python
@api.item_panel(title="Shipping", order=20)
def shipping(item, request, db):
    oz = api.get(item, "weight_oz")
    if oz is None:
        return None                     # None or "" hides the card
    return f"<p>Ships as <b>{'First Class' if oz < 16 else 'Ground Advantage'}</b>.</p>"


@api.dashboard_card(title="Aging stock")
def aging(request, db):
    ...
    return f'<div class="kpi"><div class="v">{n}</div><div class="s">items over 180 days</div></div>'


api.nav("Sizes in stock", api.url("sizes"), icon="tag")     # menu → Plugins group
api.nav("Plugin admin", api.url("admin"), icon="sliders", admin=True)   # admins only
```

* **Item panels** show on the item page under the item's details, as cards with your `title`. They're called as `fn(item, request, db)`.
* **Dashboard cards** show at the bottom of the dashboard, two per row. They're called as `fn(request, db)`.
* **Return HTML as a string.** FlipDesk inserts it as is, so **escape anything that came from users or outside sources** with `html.escape()`. Item titles, notes and field values all count.
* **Menu entries** appear in a *Plugins* group in the side menu, which shows only when there is at least one. `icon` is one of FlipDesk's icon names: `home box tag shelf scan check layers dollar receipt car chart file repeat alert bell sliders link database user search plus download printer cloud phone key server globe terminal puzzle sparkle`.
* **Buttons that change something** must be POST forms carrying the CSRF token:

  ```python
  f'<form method="post" action="{api.url(f"items/{item.id}/mark")}" class="inline">'
  f'{api.csrf_input(request)}<button class="btn sm">Mark checked</button></form>'
  ```

**CSS you can use** (FlipDesk's own classes, which follow its light and dark themes): `card`, `btn`, `btn primary`, `btn sm`, `btn danger`, `row` (flex row), `spacer`, `fields` (form grid), `field`, `help`, `muted`, `small`, `mono`, `pill` (+ `listed`, `sold`, `error`, `info`), `flash` / `flash err`, `kpi` with `v` and `s`, `table.kv`, `pos` / `neg` (green/red numbers), `inline` (inline form).

---

## 10. Pages, forms and JSON endpoints

`api.router()` returns a FastAPI `APIRouter` mounted at **`/plugins/<id>`**. Add routes to it **inside `register()`**.

```python
from fastapi import Request
from app.db import SessionLocal
from app.models import Item


def register(api):
    router = api.router()                   # api.router(admin=True) for admin-only pages
    api.nav("Vinyl report", api.url("report"), icon="chart")

    @router.get("/report")                  # → /plugins/vinyl/report
    def report(request: Request):
        db = SessionLocal()
        try:
            items = db.query(Item).filter(Item.custom_json.like('%"vinyl.%')).all()
            return api.render(request, "report.html", {"items": items, "api": api})
        finally:
            db.close()

    @router.post("/items/{iid}/mark")
    async def mark(iid: int, request: Request):
        await api.web.form(request)         # parses the form AND checks the CSRF token; always call it on POSTs
        db = SessionLocal()
        try:
            it = db.get(Item, iid)
            api.set(it, "checked", True)
            db.commit()
        finally:
            db.close()
        return api.web.redirect(f"/inventory/{iid}", request, "Marked as checked.")   # flash message; add "err" for red

    @router.get("/api/count")               # JSON: return a dict
    def count():
        return {"vinyl": 42}
```

* **Who can reach it.** Plugin pages need a signed-in user, and with `api.router(admin=True)` an admin. They answer 404 while the plugin is turned off. Requests from the Windows/Android apps' API tokens don't reach plugin pages; those are for the web app.
* **Annotate `request: Request`** (imported from `fastapi`) so FastAPI passes the request in. Path and query parameters work as usual in FastAPI.
* **Database sessions.** Open one with `SessionLocal()` and close it in `finally`, or use `db: Session = Depends(get_db)` from `app.db` as FlipDesk's own routes do.
* **Templates** live in your `templates/` folder. `api.render(request, "report.html", ctx)` renders `templates/report.html` with FlipDesk's layout available. Extend it:

  ```jinja
  {% extends "base.html" %}
  {% block title %}Vinyl report{% endblock %}
  {% block content %}
  <div class="topbar"><div><h1>Vinyl report</h1></div></div>
  <div class="card"><table>
    {% for it in items %}<tr><td><a href="/inventory/{{ it.id }}">{{ it.title }}</a></td>
      <td>{{ api.get(it, 'media') or '—' }}</td><td class="r">{{ it.cost|money }}</td></tr>{% endfor %}
  </table></div>
  {% endblock %}
  ```

  Jinja escapes values automatically. FlipDesk's filters are available: `money`, `pct`, `dt` (date format, e.g. `{{ d|dt('%b %d') }}`). So are its macros: `{% from "_m.html" import csrf_input with context %}` then `{{ csrf_input() }}` inside forms. To include one of your own templates from another, use its full name: `{% include "plugins/vinyl/part.html" %}`.
* **Static files** in `static/` are served at `/plugins/<id>/static/<path>`, e.g. `<link rel="stylesheet" href="/plugins/vinyl/static/vinyl.css">`.

---

## 11. Scheduled jobs

```python
def refresh_prices(db):
    ...
    return "updated 12 items"        # optional: shown in the job history

api.job(refresh_prices, hours=6, name="refresh_prices")    # or minutes=30
```

The job runs every interval while the plugin is on, starting one interval after FlipDesk starts. It gets its own database session (`db`), which you commit yourself. Each run is recorded on the **Jobs** page as `plugin:<id>:<name>`, with your return value or the error. A job never runs twice at the same time. When the plugin is turned off, its runs are skipped.

---

## 12. Storage, alerts and the item timeline

**Key/value store.** `api.store` keeps small JSON-able values in FlipDesk's database (table `plugin_data`), separate for each plugin:

```python
api.store.set("last_run", "2026-12-21")
api.store.get("last_run")                    # "2026-12-21"
api.store.get("missing", default=0)          # 0
api.store.delete("last_run")
api.store.set(f"draft:{item.uuid}", {...}, db=db)   # inside your own transaction: pass db and commit yourself
```

Without `db=` each call opens and commits its own session. Key on `item.uuid` rather than `item.id` when it matters: uuids are stable across the apps.

**Files.** `api.data_dir` is a folder under `DATA_DIR`, so it's included in FlipDesk's volume and in your own backups of it. FlipDesk's built-in backup covers the database, so `api.store` data is backed up and `api.data_dir` files are not.

**Alerts.** `api.notify("Title", "body", link="/inventory/12")` adds an entry to the bell menu. It also sends the alert to the channels set up in Settings → Alerts (ntfy, Discord, email…). Pass `push=False` for the bell only.

**Item timeline.** `api.timeline(item, "Checked by vinyl plugin", db)` adds a line to the item's product timeline. Commit the session yourself.

---

## 13. Working with FlipDesk's data

The `api` object, the models below and the events and filters are the supported surface. Other `app.…` modules are importable but may change between releases.

```python
from app.db import SessionLocal, get_db
from app.models import Item, Sale, Listing, Expense, Location, BulkBuy
from app.util import utcnow, money, parse_date, to_float
```

| Model | Useful fields |
|---|---|
| `Item` | `id`, `uuid`, `sku`, `title`, `status` (`unlisted` / `listed` / `sold` / `written_off`), `quantity`, `quantity_sold`, `cost` (total for all units), `unit_cost`, `source`, `purchase_date`, `storage_location`, `location`, `category`, `brand`, `condition`, `notes`, `photo` (path under `DATA_DIR/uploads`), `custom`, `listings`, `sales`, `created_at`, `listed_at`, `sold_at` |
| `Sale` | `id`, `marketplace`, `order_id`, `sale_date`, `title`, `sku`, `quantity`, `sale_price`, `shipping_charged`, `marketplace_fees`, `ad_fees`, `shipping_cost`, `other_fees`, `refund_amount`, `status`, `item`, and the computed `gross`, `total_costs`, `cogs`, `net_profit`, `roi` |
| `Listing` | `ebay_item_id`, `item`, `title`, `sku`, `price`, `quantity`, `status`, `watch_count`, `image_url`, `url`, `start_time`, `promoted`, `best_offer` |
| `Expense` | `expense_date`, `category`, `description`, `vendor`, `amount`, `item_id` |
| `Location` | `name`, `code`, `items` |

* Items' `status` is worked out from listings and sales. Don't set it yourself except for `written_off`.
* Changes you make through these models flow to the Windows/Android apps on their next sync: the change feed is updated automatically.
* Money values are plain floats in the store currency. Use `round(x, 2)`.

---

## 14. The Windows and Android apps

The apps API (`/api/v1`) is version **3** in FlipDesk 1.9:

* **`GET /api/v1/meta`** has `custom_fields`: one entry per section, with `plugin`, `title`, `description` and `fields`. Each field carries `key` (the full key, e.g. `clothing.size`), `label`, `type`, `options`, `unit` (resolved to text), `help`, `placeholder`, `required`, `list_column` and `width`. It also has `plugins`, a list of the turned-on plugins with `id`, `name` and `version`.
* **Item records** carry `custom`, the same object as `item.custom`.
* **Pushing changes:** `custom` is writable. Send `{"custom": {"old": {…}, "new": {…}}}` like any field, and the server merges **key by key**. Two devices editing different fields of the same item never conflict. When the same key was changed on the server since `old`, that key is reported as the conflict `custom.<plugin>.<field>` and the server's value stands. Values are validated exactly as on the web, and every plugin's `item.before_save` runs, so a `PluginError` rejects the change with your message.

The FlipDesk 1.9 apps draw these fields in the item form and on the item page, search them, and edit them offline. Panels, dashboard cards and plugin pages are web-only. The apps show an **Open web app** link for those.

---

## 15. Python packages

Plugins run on FlipDesk's Python (3.12) and can import anything FlipDesk itself ships with:

`fastapi`, `starlette`, `jinja2`, `sqlalchemy`, `httpx`, `apscheduler`, `pyyaml` (`yaml`), `cryptography`, `pyjwt` (`jwt`), `qrcode`, `reportlab`, `pyotp`, `itsdangerous`, `markupsafe`, and the standard library.

That works everywhere: Docker, the Windows server and source installs. List what you use in `requires` so a missing package gives a clear message.

If you need **another package**:

* **Docker:** build a small image on top of FlipDesk:

  ```dockerfile
  FROM flipdesk:1.9.0          # the FlipDesk image you built or use
  RUN pip install --no-cache-dir beautifulsoup4==4.13.4
  ```

* **Windows server:** its Python is private to FlipDesk. Prefer pure-Python packages: put the package's files in a `vendor/` folder inside your plugin and add it to `sys.path` at the top of `plugin.py`:

  ```python
  import sys, pathlib
  sys.path.insert(0, str(pathlib.Path(__file__).parent / "vendor"))
  ```

---

## 16. Packaging and installing

A plugin package is a **.zip** holding either the plugin folder, or the folder's contents at the top level:

```
vinyl-1.0.0.zip                   vinyl-1.0.0.zip
└── vinyl/                  or    ├── plugin.toml
    ├── plugin.toml               ├── plugin.py
    ├── plugin.py                 └── templates/…
    └── templates/…
```

```bash
cd my-plugins && zip -r vinyl-1.0.0.zip vinyl -x '*/__pycache__/*'
```

* **Install:** Settings → Plugins → *Add a plugin* → choose the zip → **Install**, then **Turn on**. FlipDesk unpacks it into `CONFIG_DIR/plugins/<id>/`. Zips with paths that escape the folder are refused, and the size limit is 20 MB.
* **Update:** upload the new zip. It replaces the folder, and a restart runs the new code if the old version was loaded.
* **Remove:** **Remove** on Settings → Plugins (installed plugins only; bundled plugins can only be turned off). Values it stored on items are kept.
* **By hand:** copy the folder into `CONFIG_DIR/plugins/` and reload Settings → Plugins.

---

## 17. Testing

FlipDesk's own plugin tests (`tests/test_plugins.py`) show the pattern. Use a temporary data folder, FastAPI's `TestClient`, and turn plugins on through the same page an admin uses:

```python
import os, re, sys, tempfile
t = tempfile.mkdtemp()
os.environ.update(DATA_DIR=t + "/data", CONFIG_DIR=t + "/config")
sys.path.insert(0, "/path/to/flipdesk")            # the repo root

from fastapi.testclient import TestClient
from app.main import app

def csrf(c, url):
    return re.search(r'name="_csrf" value="([^"]+)"', c.get(url).text).group(1)

with TestClient(app) as c:
    c.post("/setup", data={"username": "admin", "password": "password123", "password2": "password123",
                           "_csrf": csrf(c, "/setup")})
    tok = csrf(c, "/settings/plugins")
    c.post("/settings/plugins/vinyl/enable", data={"_csrf": tok})
    r = c.post("/inventory/new", data={"_csrf": tok, "title": "Abbey Road", "quantity": "1",
                                       "cf__vinyl__year": "1969", "cf__vinyl__media": "VG+"})
    assert r.status_code == 200
```

To test from your own folder, copy or symlink the plugin into `CONFIG_DIR/plugins/` before creating the client. Form inputs for fields are named `cf__<plugin>__<key>`.

**Outside APIs:** don't call them in tests. Give your module a swappable transport, as the ChatGPT plugin does with `_transport`, and use `httpx.MockTransport`:

```python
gpt = sys.modules["flipdesk_plugins.chatgpt"]
gpt._transport = httpx.MockTransport(lambda req: httpx.Response(200, json={...}))
```

Pure helper functions, such as the computers plugin's `normalize_cpu`, can be tested on their own without FlipDesk.

---

## 18. Debugging and common mistakes

* Errors from loading show on **Settings → Plugins**, with the full traceback in the FlipDesk log (`docker logs flipdesk`, or the Windows manager's *Logs*). Errors from hooks, filters, panels and cards show there as "Last error".
* `api.log.info(...)` writes to the same log under `flipdesk.plugin.<id>`.

| Symptom | Cause |
|---|---|
| "folder name (x) must match the plugin id (y)" | Rename the folder or the id: they must be equal. |
| "unknown event" / "unknown filter" | A typo in the event or filter name. The lists are in §7 and §8, and on Settings → Plugins → *For plugin authors*. |
| A page returns `422` with `"loc": ["query", "request"]` | The route function's `request` parameter isn't annotated `request: Request` (imported from `fastapi`). |
| A page returns `404` | The plugin is off, or the route was added outside `register()`, or the path is missing `/plugins/<id>`. Use `api.url()`. |
| POST returns "Form expired or invalid (CSRF)" | Your form lacks `api.csrf_input(request)`, or the handler didn't call `await api.web.form(request)`. |
| Changed `item.custom["x"] = 1` but nothing saved | `item.custom` returns a copy. Assign a whole dict or use `api.set()`. |
| Code changes don't show | Restart FlipDesk: loaded plugins aren't reloaded. |
| "needs FlipDesk X or newer" | `min_flipdesk` is higher than the running version. |

---

## 19. Compatibility

* The plugin API is version **1** (`app.plugins.PLUGIN_API_VERSION`), introduced in FlipDesk **1.9.0**. Additions, such as new events, filters, field types or `api` methods, keep the version. Anything that would break existing plugins raises it and is noted in the CHANGELOG.
* Set `min_flipdesk` to the version whose features you use.
* Stored values (`item.custom`, `api.store`, settings) are plain JSON in FlipDesk's database. They're in FlipDesk's full export and backups, and they move with the database to Postgres or MySQL.

---

## 20. The sample plugins, explained

### Clothing & shoes (`plugins/clothing`)

* **Fields:** department, type, tagged size, size type, shoe width, color, material, style/fit, *New with tags*, nine flat measurements (pit to pit, length, shoulder, sleeve, waist, hips, inseam, rise, leg opening) and flaws. Department and size are inventory columns.
* **Settings:** measurement units (in/cm), which change every measurement field live through a `unit` function; and whether *New with tags* sets the item's condition.
* **`item.before_save`:** uppercases letter sizes (`m` → `M`), tidies `32 X 30` → `32x30`, refuses impossible measurements, and sets the condition for NWT items.
* **Title ideas** such as `NWT Patagonia Men's Jacket / Coat Size L Teal`.
* **Panel:** a *Measurements for your listing* block to paste into your description.
* **Page:** *Sizes in stock* (`/plugins/clothing/sizes`), units in inventory grouped by department and size. Each size links to an inventory search.

### Computers & parts (`plugins/computers`)

* **Fields:** device type, model, part number, CPU, cores, base clock, RAM and RAM type, storage and type, graphics, screen size and resolution, touchscreen, OS, battery health and cycles, charger, serial number, locks, testing status and test notes. CPU, RAM and testing are inventory columns. The serial number is searchable but never used in titles.
* **`item.before_save`:** normalises CPU names (Intel Core iX, Core Ultra and Ryzen, with PRO kept). It checks battery health, clock speed and RAM, and sets *For parts or not working* as the condition when testing says so. It can optionally refuse to save a listed machine whose locks weren't checked.
* **Title ideas** such as `Lenovo ThinkPad T480 14" Laptop i5-8350U 16GB RAM 512GB NVMe SSD Windows 11 Pro`.
* **Panel:** a spec sheet for your description, with a warning for locked or unchecked machines.
* **Dashboard card:** *Computers to test*, a count of untested machines plus locked ones.
* **`inventory.query` filter:** `/inventory?computers=untested` and `/inventory?computers=locked`.

### ChatGPT listing assistant (`plugins/chatgpt`)

* **Setup:** Settings → Plugins → *ChatGPT listing assistant* → **Turn on**. Under *Settings*, paste an API key from platform.openai.com. The default model is `gpt-6-luna`, OpenAI's low-cost model, and any chat model that accepts images works.
* **Ollama or another local server:** set *API address* to its OpenAI-compatible address (e.g. `http://ollama:11434/v1`), set *Model* to a vision model you've pulled, and leave the key empty. Nothing leaves your network.
* **On each item page** a *ChatGPT* card offers:
  * **Write title & description.** It sends the item's details (title, brand, condition, notes and every plugin field with its unit) plus the photo (your upload, or the eBay picture on OpenAI). It asks for an honest, keyword-first title of 80 characters or fewer and a plain-text description. The draft is saved with the item (`api.store`): **Use as item title**, copy the description, or **Discard**.
  * **Fill empty fields.** It asks the model to fill only the empty fields it can read from the photo, title or notes. Answers are validated like the form: an answer outside a select's options is dropped. Other plugins' `item.before_save` runs on the result, and the item timeline records what was filled.
* **Privacy:** serial numbers (`computers.serial`) are never sent. Turn off *Send the item photo* to send text only.
* **Background drafts (optional):** every 30 minutes, it writes drafts for up to 10 items added in the last day.
* Token usage is totalled in the plugin's store (`tokens_used`).
* It shows how to call an outside API with `httpx`, keep secrets in settings, post from panel buttons to the plugin's own routes, use `api.store`, and run a job.
