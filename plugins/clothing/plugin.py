"""Clothing & shoes — a sample FlipDesk plugin.

Shows: a field section with select/number/bool/textarea fields, a setting that changes the field
units live, item.before_save (clean-up + validation), a title-suggestions filter, an item-page panel,
and a page of its own (router + template + menu entry).
"""
from __future__ import annotations

import html
import re
from collections import Counter

from fastapi import Request

DEPARTMENTS = ["Men", "Women", "Unisex Adult", "Boys", "Girls", "Unisex Kids", "Baby"]
GARMENTS = ["Top", "T-Shirt", "Button-Up Shirt", "Polo", "Sweater", "Hoodie / Sweatshirt", "Jacket / Coat", "Vest",
            "Dress", "Skirt", "Jeans", "Pants", "Shorts", "Activewear", "Swimwear", "Suit / Blazer", "Sleepwear",
            "Shoes", "Boots", "Hat", "Bag", "Accessory", "Other"]
SIZE_TYPES = ["Regular", "Petite", "Plus", "Big & Tall", "Tall", "Juniors", "Maternity", "Husky", "Slim"]
SHOE_WIDTHS = ["Narrow", "Medium", "Wide", "Extra Wide"]
MEASUREMENTS = [  # key, label, what to measure
    ("pit_to_pit", "Pit to pit", "Lay flat, armpit seam to armpit seam."),
    ("length", "Length", "Top of the shoulder by the collar to the hem."),
    ("shoulder", "Shoulder", "Shoulder seam to shoulder seam."),
    ("sleeve", "Sleeve", "Shoulder seam to the cuff."),
    ("waist", "Waist", "Lay flat, straight across the waistband, then double it."),
    ("hips", "Hips", "Lay flat across the widest point, then double it."),
    ("inseam", "Inseam", "Crotch seam to the hem."),
    ("rise", "Rise", "Crotch seam to the top of the waistband."),
    ("leg_opening", "Leg opening", "Straight across the hem, lay flat."),
]
LETTER_SIZES = {"xxs", "xs", "s", "m", "l", "xl", "xxl", "xxxl", "1x", "2x", "3x", "4x", "5x", "2xl", "3xl", "4xl", "5xl", "os"}


def register(api):
    api.setting("units", "Measurement units", type="choice", choices=["in", "cm"], default="in",
                help="Used for every measurement field and in the measurement block.")
    api.setting("nwt_condition", "Set condition for New with tags", type="bool", default=True,
                help="When “New with tags” is ticked and the item has no condition yet, set it to “New with tags”.")

    unit = lambda: api.get_setting("units") or "in"   # noqa: E731 — evaluated each time the form is drawn
    F = api.Field
    api.item_fields("Clothing", [
        F("department", "Department", "select", options=DEPARTMENTS, list_column=True),
        F("garment", "Type", "select", options=GARMENTS),
        F("size", "Tagged size", placeholder="M, 32x30, 8.5, 10P…", list_column=True,
          help="Exactly as the tag reads."),
        F("size_type", "Size type", "select", options=SIZE_TYPES),
        F("shoe_width", "Shoe width", "select", options=SHOE_WIDTHS),
        F("color", "Color"),
        F("material", "Material", placeholder="100% cotton"),
        F("style", "Style / fit", placeholder="Slim fit, crewneck, bootcut…"),
        F("nwt", "New with tags", "bool"),
        *[F(k, label, "number", unit=unit, help=h) for k, label, h in MEASUREMENTS],
        F("flaws", "Flaws", "textarea", placeholder="Small mark on left cuff (pictured)…"),
    ], description="Fill what applies — empty fields are left out of titles and the measurement block.", order=20)

    @api.on("item.before_save")
    def tidy(item, db, source):
        v = api.values(item)
        if not v:
            return
        size = (v.get("size") or "").strip()
        if size:
            fixed = size.upper() if size.lower() in LETTER_SIZES else re.sub(r"\s*[xX]\s*", "x", size)
            if fixed != size:
                api.set(item, "size", fixed)
        for k, label, _ in MEASUREMENTS:
            m = v.get(k)
            if m is not None and not (0 < m < 400):
                raise api.PluginError(f"{label} looks wrong ({m:g}). Enter it in {unit()}.")
        if v.get("nwt") and not item.condition and api.get_setting("nwt_condition"):
            item.condition = "New with tags"

    @api.filter("item.title_suggestions")
    def titles(out, item):
        v = api.values(item)
        if not v:
            return out
        dept = v.get("department") or ""
        dept_word = {"Men": "Men's", "Women": "Women's", "Boys": "Boys'", "Girls": "Girls'", "Baby": "Baby"}.get(dept, "")
        size = v.get("size")
        size_txt = f"Size {size}" + (f" {v['size_type']}" if v.get("size_type") not in (None, "Regular") else "") if size else ""
        parts = [item.brand, dept_word, v.get("style"), v.get("garment") if v.get("garment") != "Other" else None,
                 size_txt, v.get("color"), v.get("material")]
        t = " ".join(p for p in parts if p)
        if v.get("nwt"):
            out.append(f"NWT {t}")
        out.append(t)
        if item.brand and size:
            out.append(" ".join(p for p in [item.brand, dept_word, v.get("garment"), size_txt, v.get("color")] if p))
        return out

    @api.item_panel(title="Measurements for your listing", order=20)
    def panel(item, request, db):
        text = measurement_block(api, item)
        if not text:
            return None
        return (f'<textarea readonly rows="{text.count(chr(10)) + 2}" style="width:100%;font-family:inherit" '
                f'onclick="this.select()">{html.escape(text)}</textarea>'
                '<div class="help">Click to select, then paste into your listing description.</div>')

    # ---- a page of our own: sizes in stock
    router = api.router()
    api.nav("Sizes in stock", api.url("sizes"), icon="tag")

    @router.get("/sizes")
    def sizes(request: Request):
        from app.db import SessionLocal
        from app.models import Item
        db = SessionLocal()
        try:
            items = (db.query(Item).filter(Item.status.in_(("unlisted", "listed")),
                                           Item.custom_json.like('%"clothing.%')).all())
            grid: dict[str, Counter] = {}
            for it in items:
                v = api.values(it)
                dept = v.get("department") or "No department"
                left = (it.quantity or 1) - (it.quantity_sold or 0)
                grid.setdefault(dept, Counter())[v.get("size") or "—"] += left if left > 0 else 1
            rows = [(d, sorted(c.items(), key=lambda kv: _size_key(kv[0])), sum(c.values()))
                    for d, c in sorted(grid.items(), key=lambda kv: (DEPARTMENTS + ["No department"]).index(kv[0])
                                       if kv[0] in DEPARTMENTS + ["No department"] else 99)]
            return api.render(request, "sizes.html", {"rows": rows, "total": sum(r[2] for r in rows)})
        finally:
            db.close()


def measurement_block(api, item) -> str:
    v = api.values(item)
    u = api.get_setting("units") or "in"
    lines = [f"{label}: {v[k]:g} {u}" for k, label, _ in MEASUREMENTS if v.get(k) is not None]
    out = []
    if v.get("size"):
        out.append(f"Tagged size: {v['size']}" + (f" ({v['size_type']})" if v.get("size_type") else ""))
    if lines:
        out.append("Measurements (taken flat):")
        out += ["  " + x for x in lines]
    if v.get("material"):
        out.append(f"Material: {v['material']}")
    if v.get("flaws"):
        out.append(f"Flaws: {v['flaws']}")
    return "\n".join(out)


_ORDER = ["XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "XXXL", "3XL", "4XL", "5XL"]


def _size_key(s: str):
    if s.upper() in _ORDER:
        return (0, _ORDER.index(s.upper()), s)
    m = re.match(r"(\d+(\.\d+)?)", s)
    return (1, float(m.group(1)), s) if m else (2, 0, s)
