"""ChatGPT listing assistant — a sample FlipDesk plugin.

Shows: secret settings, an item panel with buttons that POST to the plugin's own routes, calling an
outside API, the per-plugin store (drafts + token usage), and a scheduled job.

Works with the OpenAI API and with OpenAI-compatible servers (Ollama, LM Studio, vLLM, LiteLLM…):
set "API address" to e.g. http://ollama:11434/v1 and "Model" to a vision model you have pulled.
"""
from __future__ import annotations

import base64
import html
import json
import mimetypes
from datetime import timedelta

import httpx
from fastapi import Request

from app import config
from app.db import SessionLocal
from app.models import Item
from app.plugins import coerce_value, host
from app.util import utcnow

OPENAI = "https://api.openai.com/v1"
_transport = None          # tests swap in an httpx.MockTransport

SYSTEM_WRITE = """You write eBay listings for a reseller. Rules:
- Use only facts you are given or that are clearly visible in the photo. Never invent specs, sizes,
  measurements, model numbers, materials or condition details. If something is unknown, leave it out.
- Title: at most 80 characters, the words buyers search for first (brand, model/item type, key specs, size,
  color). No ALL CAPS words except brand styling or sizes, no emoji, no hype ("L@@K", "WOW", "RARE" unless given).
- Description: plain text. One short opening line, then the details as "- " bullet lines (specs or measurements
  exactly as given, with their units), then a line on condition including every flaw you were given.
- Return JSON: {"title": "...", "description": "...", "notes": "anything the seller should check, or empty"}"""

SYSTEM_FILL = """You help a reseller catalogue an item. You get the item's details, maybe a photo, and a list of
EMPTY fields. Fill a field only when the photo, title or notes make the value clear — a label or tag you can read,
an obvious color, a model name in the title. Do not guess measurements, serial numbers, battery health or anything
you can't see. For fields with options, use one of the options exactly. Numbers are plain numbers in the field's
unit. Return JSON: {"fields": {"<key>": value, ...}} with only the fields you are sure of (it may be empty)."""


def register(api):
    api.setting("api_key", "API key", secret=True,
                help="From platform.openai.com → API keys. Stored encrypted. Leave empty for a local server that doesn't need one.")
    api.setting("model", "Model", default="gpt-6-luna",
                help="Any chat model that accepts images, e.g. gpt-6-luna (low cost) or gpt-6.1-terra. "
                     "For Ollama, the name of a vision model you've pulled.")
    api.setting("base_url", "API address", default=OPENAI,
                help="Leave as is for OpenAI. For an OpenAI-compatible server use its /v1 address, e.g. http://ollama:11434/v1")
    api.setting("send_photo", "Send the item photo", type="bool", default=True,
                help="Lets the model read tags and labels. Turn off to send text only.")
    api.setting("instructions", "Extra instructions", default="",
                help="Added to every request, e.g. “Mention free shipping” or “Write in a friendly tone”.")
    api.setting("auto_draft", "Draft new items in the background", type="bool", default=False,
                help="Every 30 minutes, write a draft for up to 10 items added in the last day that don't have one.")

    def draft_key(item):
        return f"draft:{item.uuid or item.id}"

    # ------------------------------------------------------------------ item page panel
    @api.item_panel(title="ChatGPT", order=10)
    def panel(item, request, db):
        csrf = api.csrf_input(request)
        base = api.url(f"items/{item.id}")
        if not api.get_setting("api_key") and (api.get_setting("base_url") or OPENAI).startswith(OPENAI):
            return ('<p class="small muted">Add your OpenAI API key in <a href="/settings/plugins#p-chatgpt">'
                    'Settings → Plugins</a> to write listings with ChatGPT.</p>')
        d = api.store.get(draft_key(item), db=db)
        out = ['<div class="row" style="gap:6px;flex-wrap:wrap">',
               f'<form method="post" action="{base}/write" class="inline">{csrf}<button class="btn sm primary">'
               f'{"Rewrite" if d else "Write"} title &amp; description</button></form>',
               f'<form method="post" action="{base}/fill" class="inline">{csrf}<button class="btn sm">'
               'Fill empty fields</button></form></div>']
        if d:
            t, desc = html.escape(d.get("title") or ""), html.escape(d.get("description") or "")
            out.append(f'<h3 style="margin-top:14px">Title <span class="small muted">{len(d.get("title") or "")}/80</span></h3>'
                       f'<div class="row" style="flex-wrap:nowrap;gap:6px"><input type="text" readonly value="{t}" style="flex:1" onclick="this.select()">'
                       f'<form method="post" action="{base}/use-title" class="inline">{csrf}<button class="btn sm">Use as item title</button></form></div>'
                       f'<h3 style="margin-top:12px">Description</h3>'
                       f'<textarea readonly rows="8" style="width:100%;font-family:inherit" onclick="this.select()">{desc}</textarea>')
            if d.get("notes"):
                out.append(f'<div class="flash" style="margin-top:8px">Check: {html.escape(d["notes"])}</div>')
            out.append(f'<div class="help">Drafted {html.escape(d.get("at", ""))} with {html.escape(d.get("model", ""))}. '
                       f'Review it before you paste it into eBay. '
                       f'<form method="post" action="{base}/clear" class="inline">{csrf}<button class="btn sm" style="padding:0 6px">Discard</button></form></div>')
        return "".join(out)

    # ------------------------------------------------------------------ routes the panel posts to
    router = api.router()

    def _item(db, iid):
        it = db.get(Item, iid)
        if it is None:
            from fastapi import HTTPException
            raise HTTPException(404)
        return it

    @router.post("/items/{iid}/write")
    async def write(iid: int, request: Request):
        await api.web.form(request)
        db = SessionLocal()
        try:
            it = _item(db, iid)
            try:
                draft = write_listing(api, it)
            except AIError as exc:
                return api.web.redirect(f"/inventory/{iid}", request, f"ChatGPT: {exc}", "err")
            api.store.set(draft_key(it), draft, db=db)
            db.commit()
            return api.web.redirect(f"/inventory/{iid}", request, "ChatGPT wrote a draft — it's in the ChatGPT card.")
        finally:
            db.close()

    @router.post("/items/{iid}/fill")
    async def fill(iid: int, request: Request):
        await api.web.form(request)
        db = SessionLocal()
        try:
            it = _item(db, iid)
            try:
                filled = fill_fields(api, it)
            except AIError as exc:
                return api.web.redirect(f"/inventory/{iid}", request, f"ChatGPT: {exc}", "err")
            if not filled:
                return api.web.redirect(f"/inventory/{iid}", request, "ChatGPT wasn't sure about any of the empty fields.")
            try:
                host.emit("item.before_save", it, db, "plugin")      # let other plugins tidy / check the values
            except api.PluginError as exc:
                db.rollback()
                return api.web.redirect(f"/inventory/{iid}", request, f"Not saved: {exc}", "err")
            api.timeline(it, "ChatGPT filled: " + ", ".join(filled), db)
            db.commit()
            host.emit("item.saved", it, db, False)
            return api.web.redirect(f"/inventory/{iid}", request, "Filled: " + ", ".join(filled) + ". Check them on the edit page.")
        finally:
            db.close()

    @router.post("/items/{iid}/use-title")
    async def use_title(iid: int, request: Request):
        await api.web.form(request)
        db = SessionLocal()
        try:
            it = _item(db, iid)
            d = api.store.get(draft_key(it), db=db) or {}
            if d.get("title"):
                it.title = d["title"][:500]
                db.commit()
            return api.web.redirect(f"/inventory/{iid}", request, "Item title updated.")
        finally:
            db.close()

    @router.post("/items/{iid}/clear")
    async def clear(iid: int, request: Request):
        await api.web.form(request)
        db = SessionLocal()
        try:
            api.store.delete(draft_key(_item(db, iid)), db=db)
            db.commit()
            return api.web.redirect(f"/inventory/{iid}", request, "Draft discarded.")
        finally:
            db.close()

    # ------------------------------------------------------------------ background drafts
    def auto_draft(db):
        if not api.get_setting("auto_draft"):
            return "off"
        since = utcnow() - timedelta(days=1)
        done = 0
        for it in db.query(Item).filter(Item.created_at >= since, Item.status.in_(("unlisted", "listed"))) \
                .order_by(Item.id.desc()).limit(50):
            if done >= 10:
                break
            if api.store.get(draft_key(it), db=db):
                continue
            try:
                api.store.set(draft_key(it), write_listing(api, it), db=db)
                db.commit()
                done += 1
            except AIError as exc:
                return f"stopped after {done}: {exc}"
        return f"{done} draft(s) written"

    api.job(auto_draft, minutes=30, name="auto_draft")


# ====================================================================== the model calls
class AIError(Exception):
    pass


def item_facts(it) -> dict:
    """Everything we know about the item, with plugin fields under their labels."""
    facts = {k: getattr(it, k) for k in ("title", "brand", "category", "condition", "notes", "sku") if getattr(it, k)}
    extra = {}
    for full, f, section in host.all_fields():
        v = it.custom.get(full)
        if v in (None, ""):
            continue
        if full.startswith("computers.serial"):
            continue                                      # never send serial numbers
        extra[f"{section.title} — {f.label}"] = f"{v:g} {f.unit_text()}".strip() if isinstance(v, float) else (
            "yes" if v is True else (f"{v} {f.unit_text()}".strip() if f.unit_text() else v))
    if extra:
        facts["details"] = extra
    return facts


def _photo_part(api, it) -> dict | None:
    if not api.get_setting("send_photo"):
        return None
    if it.photo:
        p = config.DATA_DIR / "uploads" / it.photo
        mime = mimetypes.guess_type(p.name)[0] or ""
        if p.is_file() and mime in ("image/jpeg", "image/png", "image/webp", "image/gif") and p.stat().st_size < 8_000_000:
            b64 = base64.b64encode(p.read_bytes()).decode()
            return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
    base = (api.get_setting("base_url") or OPENAI).rstrip("/")
    if base == OPENAI:                                     # OpenAI can fetch eBay's picture itself
        for lst in sorted(it.listings, key=lambda x: x.id, reverse=True):
            if lst.image_url and lst.image_url.startswith("https://"):
                return {"type": "image_url", "image_url": {"url": lst.image_url}}
    return None


def chat(api, system: str, user: str, image: dict | None) -> dict:
    base = (api.get_setting("base_url") or OPENAI).rstrip("/")
    key = api.get_setting("api_key") or ""
    if not key and base == OPENAI:
        raise AIError("add your OpenAI API key in Settings → Plugins first")
    extra = (api.get_setting("instructions") or "").strip()
    content = [{"type": "text", "text": user + (f"\n\nSeller's instructions: {extra}" if extra else "")}]
    if image:
        content.append(image)
    body = {"model": api.get_setting("model") or "gpt-6-luna",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "response_format": {"type": "json_object"}}
    body["max_completion_tokens" if base == OPENAI else "max_tokens"] = 1500
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with httpx.Client(timeout=90, transport=_transport) as c:
            r = c.post(f"{base}/chat/completions", json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise AIError(f"couldn't reach {base} ({exc.__class__.__name__})") from None
    if r.status_code != 200:
        try:
            msg = r.json().get("error", {}).get("message") or r.text
        except ValueError:
            msg = r.text
        raise AIError(f"{r.status_code}: {str(msg)[:300]}")
    data = r.json()
    usage = (data.get("usage") or {}).get("total_tokens") or 0
    if usage:
        api.store.set("tokens_used", (api.store.get("tokens_used", 0) or 0) + usage)
    try:
        text = data["choices"][0]["message"]["content"] or ""
        start, end = text.find("{"), text.rfind("}")
        return json.loads(text[start:end + 1])
    except (KeyError, IndexError, ValueError):
        raise AIError("the model didn't return the expected JSON — try again or pick another model") from None


def write_listing(api, it) -> dict:
    out = chat(api, SYSTEM_WRITE, "Item:\n" + json.dumps(item_facts(it), indent=1, default=str), _photo_part(api, it))
    title = " ".join(str(out.get("title") or "").split())
    if not title:
        raise AIError("no title came back")
    return {"title": title[:80], "description": str(out.get("description") or "").strip(),
            "notes": str(out.get("notes") or "").strip(), "model": api.get_setting("model") or "",
            "at": utcnow().strftime("%Y-%m-%d %H:%M")}


def fill_fields(api, it) -> list[str]:
    """Ask for values for the item's empty plugin fields (and brand). Returns the labels that were filled."""
    cv = it.custom
    empty = []
    for full, f, _ in host.all_fields():
        if cv.get(full) in (None, "") and not full.startswith("chatgpt.") and full != "computers.serial":
            d = {"key": full, "label": f.label, "type": f.type}
            if f.options:
                d["options"] = f.options
            if f.unit_text():
                d["unit"] = f.unit_text()
            empty.append(d)
    if not it.brand:
        empty.append({"key": "brand", "label": "Brand", "type": "text"})
    if not empty:
        return []
    user = ("Item:\n" + json.dumps(item_facts(it), indent=1, default=str)
            + "\n\nEmpty fields:\n" + json.dumps(empty, indent=1))
    got = (chat(api, SYSTEM_FILL, user, _photo_part(api, it)).get("fields") or {})
    allowed = {d["key"] for d in empty}
    filled = []
    for k, v in got.items():
        if k not in allowed or v in (None, "", []):
            continue
        if k == "brand":
            it.brand = str(v)[:255]
            filled.append("Brand")
            continue
        f = host.field(k)
        try:
            val = coerce_value(f, v)
        except ValueError:
            continue
        if val is not None:
            cv[k] = val
            filled.append(f.label)
    it.custom = cv
    return filled
