"""Computers & parts — a sample FlipDesk plugin.

Shows: a big field section, item.before_save normalising and validating values, a title filter,
an item panel, a dashboard card, and an inventory.query filter that adds a new list filter
(/inventory?computers=untested).
"""
from __future__ import annotations

import html
import re

DEVICE_TYPES = ["Laptop", "Desktop", "All-in-One", "Mini PC", "Workstation", "Server", "Tablet", "Chromebook",
                "Motherboard", "CPU", "Graphics card", "RAM", "Storage drive", "Power supply", "Networking", "Other"]
RAM_TYPES = ["DDR2", "DDR3", "DDR3L", "DDR4", "DDR5", "LPDDR3", "LPDDR4", "LPDDR4X", "LPDDR5", "LPDDR5X", "Unified (Apple)"]
STORAGE_TYPES = ["SSD (NVMe)", "SSD (SATA)", "HDD", "eMMC", "SSD + HDD", "None"]
OSES = ["Windows 11 Pro", "Windows 11 Home", "Windows 10 Pro", "Windows 10 Home", "ChromeOS", "macOS", "Linux",
        "No OS", "Other"]
TESTED = ["Fully tested", "Powers on, partly tested", "Untested", "For parts / not working"]
LOCKS = ["None — checked", "BIOS / supervisor password", "Computrace / Absolute", "Enrollment / MDM locked",
         "Apple Activation Lock", "Not checked"]
LOCKED = {"BIOS / supervisor password", "Computrace / Absolute", "Enrollment / MDM locked", "Apple Activation Lock"}


def register(api):
    api.setting("normalize_cpu", "Clean up CPU names", type="bool", default=True,
                help="Turns “i7 8650u” into “Intel Core i7-8650U” and “ryzen 5 5600x” into “AMD Ryzen 5 5600X” when you save.")
    api.setting("require_lock_check", "Require a lock check before listing", type="bool", default=False,
                help="Refuse to save a laptop, desktop or tablet marked as listed when “Locks” is empty or “Not checked”.")

    F = api.Field
    api.item_fields("Computer specs", [
        F("device", "Device type", "select", options=DEVICE_TYPES),
        F("model", "Model", placeholder="ThinkPad T480, OptiPlex 7070…"),
        F("mpn", "Model / part number", placeholder="20L50000US"),
        F("cpu", "Processor", placeholder="Intel Core i5-8350U", list_column=True),
        F("cores", "CPU cores", "integer"),
        F("ghz", "Base clock", "number", unit="GHz"),
        F("ram_gb", "RAM", "integer", unit="GB", list_column=True),
        F("ram_type", "RAM type", "select", options=RAM_TYPES),
        F("storage_gb", "Storage", "integer", unit="GB", help="Use 1000 for 1 TB."),
        F("storage_type", "Storage type", "select", options=STORAGE_TYPES),
        F("gpu", "Graphics", placeholder="Intel UHD 620 / RTX 3060 6GB"),
        F("screen_in", "Screen size", "number", unit="in"),
        F("resolution", "Resolution", placeholder="1920x1080"),
        F("touch", "Touchscreen", "bool"),
        F("os", "Operating system", "select", options=OSES),
        F("battery_pct", "Battery health", "integer", unit="%"),
        F("battery_cycles", "Battery cycles", "integer"),
        F("charger", "Charger included", "bool"),
        F("serial", "Serial number", help="Not shown in titles. Searchable."),
        F("locks", "Locks", "select", options=LOCKS, help="Check BIOS, Computrace and MDM before you list."),
        F("tested", "Testing", "select", options=TESTED, list_column=True),
        F("test_notes", "Test notes", "textarea", placeholder="Memtest pass, SMART 98%, keyboard/trackpad OK…"),
    ], order=30)

    @api.on("item.before_save")
    def check(item, db, source):
        v = api.values(item)
        if not v:
            return
        if v.get("cpu") and api.get_setting("normalize_cpu"):
            fixed = normalize_cpu(v["cpu"])
            if fixed != v["cpu"]:
                api.set(item, "cpu", fixed)
        if v.get("battery_pct") is not None and not 0 <= v["battery_pct"] <= 100:
            raise api.PluginError("Battery health is a percentage from 0 to 100.")
        if v.get("ghz") is not None and not 0.1 <= v["ghz"] <= 10:
            raise api.PluginError("Base clock is in GHz (e.g. 2.4).")
        if v.get("ram_gb") is not None and not 0 < v["ram_gb"] <= 8192:
            raise api.PluginError("RAM is in GB (e.g. 16).")
        if v.get("tested") == "For parts / not working" and not item.condition:
            item.condition = "For parts or not working"
        if (api.get_setting("require_lock_check") and item.status == "listed"
                and v.get("device") in ("Laptop", "Desktop", "All-in-One", "Mini PC", "Workstation", "Tablet", "Chromebook")
                and v.get("locks") in (None, "Not checked")):
            raise api.PluginError("Check this machine for BIOS / Computrace / MDM locks before it's listed (Computer specs → Locks).")

    @api.filter("item.title_suggestions")
    def titles(out, item):
        v = api.values(item)
        if not v.get("device") and not v.get("cpu"):
            return out
        storage = _storage(v)
        screen = f'{v["screen_in"]:g}"' if v.get("screen_in") else None
        device = v.get("device") if v.get("device") not in ("Other", None) else None
        ram = f'{v["ram_gb"]}GB RAM' if v.get("ram_gb") else None
        osname = v.get("os") if v.get("os") not in ("No OS", "Other", None) else None
        parts = [item.brand, v.get("model"), screen, device, _short_cpu(v.get("cpu")), ram, storage, osname]
        out.append(" ".join(p for p in parts if p))
        if v.get("touch"):
            out.append(" ".join(p for p in [item.brand, v.get("model"), screen, "Touchscreen", device,
                                             _short_cpu(v.get("cpu")), ram, storage] if p))
        if v.get("tested") == "For parts / not working":
            out.append(" ".join(p for p in [item.brand, v.get("model"), device, "For Parts / Repair", _short_cpu(v.get("cpu"))] if p))
        return out

    @api.item_panel(title="Spec sheet", order=30)
    def panel(item, request, db):
        v = api.values(item)
        if not v:
            return None
        text = spec_sheet(v, item)
        warn = ""
        if v.get("locks") in LOCKED:
            warn = f'<div class="flash err">Locked: {html.escape(v["locks"])} — say so in the listing or list it for parts.</div>'
        elif v.get("locks") in (None, "Not checked") and v.get("device") in ("Laptop", "Desktop", "All-in-One", "Tablet", "Chromebook"):
            warn = '<div class="flash">Locks not checked yet.</div>'
        return (warn + f'<textarea readonly rows="{text.count(chr(10)) + 2}" style="width:100%;font-family:inherit" '
                f'onclick="this.select()">{html.escape(text)}</textarea>'
                '<div class="help">Click to select, then paste into your listing description.</div>')

    @api.dashboard_card(title="Computers to test")
    def card(request, db):
        from app.models import Item
        rows = db.query(Item).filter(Item.status.in_(("unlisted", "listed")),
                                     Item.custom_json.like('%"computers.%')).all()
        untested = [it for it in rows if api.get(it, "tested") in (None, "Untested")]
        locked = [it for it in rows if api.get(it, "locks") in LOCKED]
        if not untested and not locked:
            return None
        out = f'<div class="kpi"><div class="v">{len(untested)}</div><div class="s">in stock and not tested yet</div></div>'
        if untested:
            out += f'<p><a href="/inventory?computers=untested">See untested machines →</a></p>'
        if locked:
            out += f'<p class="small">{len(locked)} locked machine{"s" if len(locked) != 1 else ""} — <a href="/inventory?computers=locked">review</a></p>'
        return out

    @api.filter("inventory.query")
    def list_filter(q, params):
        from sqlalchemy import or_

        from app.models import Item
        mode = params.get("computers")
        if mode == "untested":
            return q.filter(Item.custom_json.like('%"computers.%'),
                            or_(Item.custom_json.like('%"computers.tested":"Untested"%'),
                                ~Item.custom_json.like('%"computers.tested":%')))
        if mode == "locked":
            return q.filter(or_(*[Item.custom_json.like(f'%"computers.locks":"{x}"%') for x in sorted(LOCKED)]))
        return q


# ---------------------------------------------------------------- helpers (plain functions, easy to test)
_INTEL = re.compile(r"^(?:intel\s*)?(?:core\s*)?(i[3579]|ultra\s*[3579])[\s\-]*(\d{3,5}(?:[a-z]{1,3}\d?)?)$", re.I)
_RYZEN = re.compile(r"^(?:amd\s*)?ryzen\s*([3579])\s*(?:pro\s*)?(\d{4}[a-z]{0,3})$", re.I)
_RYZEN_PRO = re.compile(r"\bpro\b", re.I)


def normalize_cpu(s: str) -> str:
    raw = re.sub(r"\s+", " ", s.strip())
    m = _INTEL.match(raw)
    if m:
        fam = m.group(1).lower().replace(" ", "")
        if fam.startswith("ultra"):
            return f"Intel Core Ultra {fam[-1]} {m.group(2).upper()}"
        return f"Intel Core {fam}-{m.group(2).upper()}"
    m = _RYZEN.match(raw)
    if m:
        pro = " PRO" if _RYZEN_PRO.search(raw) else ""
        return f"AMD Ryzen {m.group(1)}{pro} {m.group(2).upper()}"
    return raw


def _short_cpu(cpu: str | None) -> str | None:
    if not cpu:
        return None
    return re.sub(r"^(Intel Core |AMD )", "", cpu)


def _storage(v: dict) -> str | None:
    gb = v.get("storage_gb")
    if not gb:
        return None
    size = f"{gb / 1000:g}TB" if gb >= 1000 else f"{gb}GB"
    kind = {"SSD (NVMe)": "NVMe SSD", "SSD (SATA)": "SSD", "HDD": "HDD", "eMMC": "eMMC"}.get(v.get("storage_type") or "", "")
    return f"{size} {kind}".strip()


def spec_sheet(v: dict, item) -> str:
    rows = [
        ("Model", " ".join(x for x in [item.brand, v.get("model")] if x) + (f" ({v['mpn']})" if v.get("mpn") else "")),
        ("Processor", (v.get("cpu") or "") + (f", {v['cores']} cores" if v.get("cores") else "")
         + (f" @ {v['ghz']:g} GHz" if v.get("ghz") else "")),
        ("Memory", (f"{v['ram_gb']} GB" if v.get("ram_gb") else "") + (f" {v['ram_type']}" if v.get("ram_type") else "")),
        ("Storage", _storage(v) or ""),
        ("Graphics", v.get("gpu") or ""),
        ("Display", (f'{v["screen_in"]:g}"' if v.get("screen_in") else "") + (f" {v['resolution']}" if v.get("resolution") else "")
         + (" touchscreen" if v.get("touch") else "")),
        ("Operating system", v.get("os") or ""),
        ("Battery", (f"{v['battery_pct']}% health" if v.get("battery_pct") is not None else "")
         + (f", {v['battery_cycles']} cycles" if v.get("battery_cycles") is not None else "")),
        ("Charger", "Included" if v.get("charger") else ("Not included" if v.get("device") in ("Laptop", "Chromebook", "Tablet") else "")),
        ("Locks", "None" if v.get("locks") == "None — checked" else (v.get("locks") if v.get("locks") != "Not checked" else "")),
        ("Condition", v.get("tested") or ""),
    ]
    out = [f"{k}: {val.strip()}" for k, val in rows if val and val.strip()]
    if v.get("test_notes"):
        out += ["", "Testing notes:", v["test_notes"]]
    return "\n".join(out)
