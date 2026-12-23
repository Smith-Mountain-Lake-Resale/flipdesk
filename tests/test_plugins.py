"""Plugin system: loading, custom fields everywhere they show up, hooks, filters, pages, zip install,
error isolation, the apps API, and the three bundled sample plugins (ChatGPT with a mocked API).

Run:  python tests/test_plugins.py
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sys
import tempfile
import zipfile

if "DATA_DIR" not in os.environ:
    _t = tempfile.mkdtemp()
    os.environ["DATA_DIR"] = _t + "/data"
    os.environ["CONFIG_DIR"] = _t + "/config"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def tok(c, url="/settings/plugins"):
    return re.search(r'name="_csrf" value="([^"]+)"', c.get(url).text).group(1)


def ok(msg):
    print("✓", msg)


def mkzip(files: dict[str, str]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, s in files.items():
            z.writestr(n, s)
    return b.getvalue()


HELLO_TOML = '[plugin]\nid = "hello"\nname = "Hello"\nversion = "0.1.0"\ndescription = "test plugin"\n'
HELLO_PY = '''
seen = []
def register(api):
    api.item_fields("Hello", [api.Field("mood", "Mood", "select", options=["good", "bad"])])
    api.setting("cut", "Cut", type="float", default=1.5)

    @api.on("sale.created")
    def s(sale, db):
        seen.append(("sale", sale.id))
        api.notify("Hello saw a sale", f"{sale.title}", link=f"/sales/{sale.id}", push=False, db=db)
        if sale.item:
            api.timeline(sale.item, "hello was here", db)
            db.commit()

    @api.on("item.saved")
    def boom(item, db, created):
        raise RuntimeError("hello exploded")        # must not break saving

    @api.filter("sale.net_profit")
    def cut(value, sale):
        return round(value - api.get_setting("cut"), 2)

    @api.filter("csv.inventory_row")
    def row(r, item):
        r["hello_len"] = len(item.title)
        return r

    api.job(lambda db: "tick", minutes=45, name="tick")
    r = api.router()
    @r.get("/ping")
    def ping():
        return {"pong": True, "store": api.store.get("n", 0)}
'''


def main():
    from app import settings
    from app.db import SessionLocal
    from app.models import Item, Sale
    from app.plugins import INSTALLED_DIR, host

    with TestClient(app) as c:
        c.post("/setup", data={"username": "admin", "password": "password123", "password2": "password123",
                               "_csrf": tok(c, "/setup")})
        t = tok(c)

        # ------------------------------------------------------------------ discovery
        page = c.get("/settings/plugins").text
        for name in ("Clothing &amp; shoes", "Computers &amp; parts", "ChatGPT listing assistant"):
            assert name in page, name
        assert not host.enabled_ids()
        assert "cf__clothing__size" not in c.get("/inventory/new").text
        ok("bundled plugins are listed and start switched off")

        # ------------------------------------------------------------------ clothing
        r = c.post("/settings/plugins/clothing/enable", data={"_csrf": t})
        assert r.status_code == 200 and "is on" in r.text, r.text[:400]
        assert host.active("clothing")
        form = c.get("/inventory/new").text
        assert 'name="cf__clothing__size"' in form and 'name="cf__clothing__pit_to_pit"' in form and ">in<" in form
        ok("turning a plugin on adds its fields to the item form")

        base = {"_csrf": t, "title": "Patagonia fleece", "quantity": "1", "cost": "6", "brand": "Patagonia"}
        r = c.post("/inventory/new", data={**base, "cf__clothing__pit_to_pit": "900"})
        assert r.status_code == 400 and "Pit to pit looks wrong" in r.text and 'value="Patagonia fleece"' in r.text
        r = c.post("/inventory/new", data={**base, "cf__clothing__department": "Purple"})
        assert r.status_code == 400 and "choose one of" in r.text
        with SessionLocal() as db:
            assert db.query(Item).count() == 0
        ok("bad values and before_save refusals re-show the form with the message; nothing is saved")

        r = c.post("/inventory/new", data={**base, "cf__clothing__department": "Men", "cf__clothing__garment": "Jacket / Coat",
                                           "cf__clothing__size": "l", "cf__clothing__color": "Teal",
                                           "cf__clothing__pit_to_pit": "23.5", "cf__clothing__length": "28",
                                           "cf__clothing__nwt": "on", "cf__clothing__flaws": "Tiny pull on hem"})
        assert r.status_code == 200
        with SessionLocal() as db:
            it = db.query(Item).one()
            iid = it.id
            assert it.custom == {"clothing.color": "Teal", "clothing.department": "Men", "clothing.flaws": "Tiny pull on hem",
                                 "clothing.garment": "Jacket / Coat", "clothing.length": 28.0, "clothing.nwt": True,
                                 "clothing.pit_to_pit": 23.5, "clothing.size": "L"}, it.custom
            assert it.condition == "New with tags"
        ok("values are typed and stored; before_save tidied the size and set the NWT condition")

        d = c.get(f"/inventory/{iid}").text
        assert "Measurements for your listing" in d and "Pit to pit: 23.5 in" in d and "Flaws: Tiny pull on hem" in d
        assert "NWT Patagonia Men&#39;s Jacket / Coat Size L Teal" in d, re.findall(r'readonly value="([^"]+)"', d)
        assert "Tagged size" in d and "Teal" in d
        ok("item page shows the field card, the plugin panel and title ideas")

        lst = c.get("/inventory").text
        assert "<th>Department</th>" in lst and "<th>Tagged size</th>" in lst and ">L</td>" in lst
        assert "Patagonia fleece" in c.get("/inventory?q=teal").text
        assert "Patagonia fleece" not in c.get("/inventory?q=crimson").text
        ok("list columns and search include plugin fields")

        with SessionLocal() as db:
            settings.set_one(db, "PLUGIN_CLOTHING_UNITS", "cm")
        assert "Pit to pit: 23.5 cm" in c.get(f"/inventory/{iid}").text and ">cm<" in c.get(f"/inventory/{iid}/edit").text
        with SessionLocal() as db:
            settings.set_one(db, "PLUGIN_CLOTHING_UNITS", "in")
        ok("plugin settings apply without a restart (units)")

        r = c.post(f"/inventory/{iid}/edit", data={**base, "title": "Changed", "cf__clothing__length": "-3"})
        assert r.status_code == 400
        with SessionLocal() as db:
            it = db.get(Item, iid)
            assert it.title == "Patagonia fleece" and it.custom["clothing.length"] == 28.0
        r = c.post(f"/inventory/{iid}/edit", data={**base, "cf__clothing__department": "Men", "cf__clothing__size": "L",
                                                   "cf__clothing__color": "Navy", "cf__clothing__length": "28",
                                                   "cf__clothing__pit_to_pit": ""})
        with SessionLocal() as db:
            it = db.get(Item, iid)
            assert it.custom["clothing.color"] == "Navy" and "clothing.nwt" not in it.custom  # unticked → removed
            assert "clothing.pit_to_pit" not in it.custom  # field posted empty → removed
        ok("editing validates, refuses bad values without touching the item, and clears emptied fields")

        sizes = c.get("/plugins/clothing/sizes")
        assert sizes.status_code == 200 and "Sizes in stock" in sizes.text and "Men" in sizes.text and ">L <" in sizes.text.replace("\n", "")
        assert 'href="/plugins/clothing/sizes"' in c.get("/").text
        ok("plugin page (router + template) and its menu entry")

        # ------------------------------------------------------------------ CSV
        out = c.get("/data/export/inventory.csv")
        if out.status_code == 404:
            out = c.get("/data/export/inventory")
        rows = list(csv.DictReader(io.StringIO(out.text)))
        assert rows[0]["clothing.size"] == "L" and rows[0]["clothing.color"] == "Navy", rows[0]
        from app.services import data_io
        with SessionLocal() as db:
            n, errs = data_io.import_csv(db, "inventory", (
                "title,cost,clothing.size,Department,clothing_pit_to_pit\n"
                "Levi's 501,4,32x30,Men,\nBad row,1,,Martian,\n").encode())
            assert n == 1 and len(errs) == 1 and "Department" in errs[0], (n, errs)
            levi = db.query(Item).filter_by(title="Levi's 501").one()
            assert levi.custom == {"clothing.size": "32x30", "clothing.department": "Men"}
        ok("CSV export has a column per field; import fills fields by key or label and reports bad values")

        # ------------------------------------------------------------------ apps API
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "password123", "device_name": "PC"})
        H = {"Authorization": f"Bearer {r.json()['token']}"}
        m = c.get("/api/v1/meta", headers=H).json()
        assert m["server"]["api"] == 3
        sec = m["custom_fields"][0]
        assert sec["plugin"] == "clothing" and any(f["key"] == "clothing.size" and f["list_column"] for f in sec["fields"])
        assert {"id": "clothing", "name": "Clothing & shoes", "version": "1.0.0"} in m["plugins"]
        snap = c.get("/api/v1/sync/snapshot", params={"entity": "items", "limit": 50}, headers=H).json()
        rec = next(x for x in snap["rows"] if x["id"] == iid)
        assert rec["custom"]["clothing.size"] == "L"
        with SessionLocal() as db:
            uuid = db.get(Item, iid).uuid
            db_it = db.get(Item, iid)
            db_it.custom = {**db_it.custom, "clothing.size": "XL"}     # changed on the server meanwhile
            db.commit()

        def push(fields):
            return c.post("/api/v1/sync/push", headers=H, json={"ops": [
                {"id": "1", "entity": "items", "uuid": uuid, "op": "update", "fields": fields}]}).json()["results"][0]
        res = push({"custom": {"old": {"clothing.color": "Navy", "clothing.size": "L"},
                               "new": {"clothing.color": "Black", "clothing.size": "L"}}})
        assert res["status"] == "applied", res
        assert res["record"]["custom"]["clothing.color"] == "Black" and res["record"]["custom"]["clothing.size"] == "XL"
        res = push({"custom": {"old": {"clothing.size": "L"}, "new": {"clothing.size": "S"}}})
        assert res["status"] == "conflict" and res["conflicts"] == ["custom.clothing.size"], res
        res = push({"custom": {"old": {}, "new": {"clothing.pit_to_pit": 900}}})
        assert res["status"] == "rejected" and "Pit to pit" in res["error"], res
        res = push({"custom": {"old": {"clothing.department": "Men"}, "new": {"clothing.department": "Nope"}}})
        assert res["status"] == "rejected" and "choose one of" in res["error"], res
        ok("apps API: field definitions in /meta, values on items, key-by-key merge, conflicts and validation")

        # ------------------------------------------------------------------ computers
        assert c.post("/settings/plugins/computers/enable", data={"_csrf": t}).status_code == 200
        r = c.post("/inventory/new", data={"_csrf": t, "title": "ThinkPad", "brand": "Lenovo", "quantity": "1",
                                           "cf__computers__device": "Laptop", "cf__computers__model": "ThinkPad T480",
                                           "cf__computers__cpu": "i5 8350u", "cf__computers__ram_gb": "16",
                                           "cf__computers__storage_gb": "512", "cf__computers__storage_type": "SSD (NVMe)",
                                           "cf__computers__screen_in": "14", "cf__computers__os": "Windows 11 Pro",
                                           "cf__computers__battery_pct": "87", "cf__computers__serial": "PF1ABCDE",
                                           "cf__computers__locks": "Computrace / Absolute"})
        assert r.status_code == 200
        with SessionLocal() as db:
            tp = db.query(Item).filter_by(title="ThinkPad").one()
            tid = tp.id
            assert tp.custom["computers.cpu"] == "Intel Core i5-8350U"
        d = c.get(f"/inventory/{tid}").text
        assert 'Lenovo ThinkPad T480 14&#34; Laptop i5-8350U 16GB RAM 512GB NVMe SSD Windows 11 Pro' in d, \
            re.findall(r'readonly value="([^"]+)"', d)
        assert "Spec sheet" in d and "Locked: Computrace" in d and "Battery: 87% health" in d
        r = c.post("/inventory/new", data={"_csrf": t, "title": "X", "quantity": "1", "cf__computers__battery_pct": "150"})
        assert r.status_code == 400 and "Battery health is a percentage" in r.text
        dash = c.get("/").text
        assert "Computers to test" in dash and "/inventory?computers=untested" in dash and "1 locked machine" in dash
        unt = c.get("/inventory?computers=untested").text
        assert "ThinkPad" in unt and "Patagonia" not in unt
        assert "ThinkPad" in c.get("/inventory?q=PF1ABCDE").text
        ok("computers: CPU clean-up, validation, title, spec sheet, dashboard card, list filter, serial search")

        # ------------------------------------------------------------------ disable keeps data
        c.post("/settings/plugins/clothing/disable", data={"_csrf": t})
        assert "cf__clothing__size" not in c.get("/inventory/new").text
        assert c.get("/plugins/clothing/sizes").status_code == 404
        assert "<th>Department</th>" not in c.get("/inventory").text
        c.post(f"/inventory/{iid}/edit", data={**base, "title": "Patagonia fleece jacket"})
        with SessionLocal() as db:
            assert db.get(Item, iid).custom["clothing.color"] == "Black"     # kept while off
        c.post("/settings/plugins/clothing/enable", data={"_csrf": t})
        assert "Black" in c.get(f"/inventory/{iid}").text
        ok("turning a plugin off hides it everywhere but keeps its values on items")

        # ------------------------------------------------------------------ ChatGPT (mocked)
        assert c.post("/settings/plugins/chatgpt/enable", data={"_csrf": t}).status_code == 200
        gpt = sys.modules["flipdesk_plugins.chatgpt"]
        assert "Add your OpenAI API key" in c.get(f"/inventory/{tid}").text
        r = c.post("/settings/plugins/chatgpt/settings", data={"_csrf": t, "PLUGIN_CHATGPT_API_KEY": "sk-test",
                                                               "PLUGIN_CHATGPT_MODEL": "gpt-6-luna",
                                                               "PLUGIN_CHATGPT_BASE_URL": "https://api.openai.com/v1",
                                                               "PLUGIN_CHATGPT_SEND_PHOTO": "on",
                                                               "PLUGIN_CHATGPT_INSTRUCTIONS": "Mention fast shipping"})
        assert r.status_code == 200
        with SessionLocal() as db:
            assert settings.get("PLUGIN_CHATGPT_API_KEY") == "sk-test"
            from app.models import Setting
            assert db.get(Setting, "PLUGIN_CHATGPT_API_KEY").value != "sk-test"   # stored encrypted
        calls = []

        def handler(req: httpx.Request):
            body = json.loads(req.content)
            calls.append((req, body))
            sysmsg = body["messages"][0]["content"]
            if "EMPTY" in sysmsg:
                out = {"fields": {"computers.gpu": "Intel UHD 620", "computers.ram_type": "DDR4",
                                  "computers.os": "Windows 95", "computers.serial": "XYZ", "brand": "nope"}}
            else:
                out = {"title": "Lenovo ThinkPad T480 14in i5-8350U 16GB 512GB NVMe Win 11 Pro Laptop",
                       "description": "Lenovo ThinkPad T480.\n- 16 GB RAM", "notes": "Computrace lock"}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out)}}],
                                             "usage": {"total_tokens": 321}})
        gpt._transport = httpx.MockTransport(handler)

        r = c.post(f"/plugins/chatgpt/items/{tid}/write", data={"_csrf": t})
        assert r.status_code == 200 and "ChatGPT wrote a draft" in r.text
        req, body = calls[-1]
        assert req.headers["authorization"] == "Bearer sk-test" and body["model"] == "gpt-6-luna"
        assert body["max_completion_tokens"] == 1500 and body["response_format"] == {"type": "json_object"}
        user_text = body["messages"][1]["content"][0]["text"]
        assert "Intel Core i5-8350U" in user_text and "PF1ABCDE" not in user_text and "Mention fast shipping" in user_text
        d = c.get(f"/inventory/{tid}").text
        assert "Lenovo ThinkPad T480 14in i5-8350U" in d and "Check: Computrace lock" in d and "Rewrite title" in d
        c.post(f"/plugins/chatgpt/items/{tid}/use-title", data={"_csrf": t})
        with SessionLocal() as db:
            assert db.get(Item, tid).title.startswith("Lenovo ThinkPad T480 14in")
        r = c.post(f"/plugins/chatgpt/items/{tid}/fill", data={"_csrf": t})
        assert "Filled: Graphics, RAM type" in r.text, r.text[:2000]
        fill_req = calls[-1][1]["messages"][1]["content"][0]["text"].split("Empty fields:")[1]
        assert '"computers.serial"' not in fill_req and '"computers.gpu"' in fill_req and '"key": "brand"' not in fill_req
        with SessionLocal() as db:
            cv = db.get(Item, tid).custom
            assert cv["computers.gpu"] == "Intel UHD 620" and cv["computers.os"] == "Windows 11 Pro" and cv["computers.serial"] == "PF1ABCDE"
            assert db.get(Item, tid).brand == "Lenovo"
        assert host.plugins["chatgpt"].api.store.get("tokens_used") == 642
        gpt._transport = httpx.MockTransport(lambda req: httpx.Response(401, json={"error": {"message": "Incorrect API key provided"}}))
        r = c.post(f"/plugins/chatgpt/items/{tid}/write", data={"_csrf": t})
        assert "ChatGPT: 401: Incorrect API key provided" in r.text
        c.post(f"/plugins/chatgpt/items/{tid}/clear", data={"_csrf": t})
        assert "Rewrite title" not in c.get(f"/inventory/{tid}").text
        ok("ChatGPT: settings (secret encrypted), write/use title/fill/clear, serial never sent, bad values ignored, API errors shown")

        # ------------------------------------------------------------------ install from zip
        bad = mkzip({"evil/plugin.toml": HELLO_TOML.replace("hello", "evil"), "evil/../../escape.py": "x"})
        r = c.post("/settings/plugins/install", data={"_csrf": t}, files={"file": ("evil.zip", bad, "application/zip")})
        assert "unsafe path" in r.text and not (INSTALLED_DIR / "evil").exists()
        assert "isn&#39;t a .zip" in c.post("/settings/plugins/install", data={"_csrf": t},
                                             files={"file": ("x.zip", b"nope", "application/zip")}).text
        r = c.post("/settings/plugins/install", data={"_csrf": t},
                   files={"file": ("hello.zip", mkzip({"hello/plugin.toml": HELLO_TOML, "hello/plugin.py": HELLO_PY}), "application/zip")})
        assert "Installed Hello" in r.text and (INSTALLED_DIR / "hello" / "plugin.py").is_file()
        r = c.post("/settings/plugins/hello/enable", data={"_csrf": t})
        assert host.active("hello"), host.plugins["hello"].error
        from app.services import scheduler
        assert "plugin:hello:tick" in scheduler.JOBS and scheduler.run_job("plugin:hello:tick") == "tick"
        assert c.get("/plugins/hello/ping").json() == {"pong": True, "store": 0}
        ok("zip install (zip-slip and junk refused), enable at runtime, routes and scheduled job")

        # sale.created + net profit filter + error isolation
        r = c.post("/sales/new", data={"_csrf": t, "marketplace": "Poshmark", "sale_date": "2026-12-01", "quantity": "1",
                                       "sale_price": "30", "shipping_charged": "0", "item_id": str(iid),
                                       "marketplace_fees": "6", "title": "Patagonia fleece"})
        mod = sys.modules["flipdesk_plugins.hello"]
        assert mod.seen and mod.seen[-1][0] == "sale"
        from app.models import ItemEvent, Notification
        with SessionLocal() as db:
            assert db.query(Notification).filter_by(kind="plugin:hello", title="Hello saw a sale").count() == 1
            assert db.query(ItemEvent).filter_by(item_id=iid, kind="hello", detail="hello was here").count() == 1
        with SessionLocal() as db:
            s = db.query(Sale).one()
            base_profit = round(s.net_before_cogs - (s.cogs or 0), 2)
            assert s.net_profit == round(base_profit - 1.5, 2), (s.net_profit, base_profit)
        r = c.post(f"/inventory/{iid}/edit", data={**base, "title": "Still saves"})
        assert r.status_code == 200
        with SessionLocal() as db:
            assert db.get(Item, iid).title == "Still saves"
        assert "hello exploded" in c.get("/settings/plugins").text
        out = c.get("/data/export/inventory.csv")
        if out.status_code == 404:
            out = c.get("/data/export/inventory")
        assert "hello_len" in out.text.splitlines()[0]
        ok("sale.created event, sale.net_profit filter, csv filter; a crashing hook is logged and shown, saving still works")

        # broken plugin: error shown, stays off
        broken = mkzip({"plugin.toml": HELLO_TOML.replace('"hello"', '"broken"').replace("Hello", "Broken"),
                        "plugin.py": "def register(api):\n    api.on('no.such.event', print)\n"})
        c.post("/settings/plugins/install", data={"_csrf": t}, files={"file": ("broken.zip", broken, "application/zip")})
        r = c.post("/settings/plugins/broken/enable", data={"_csrf": t})
        assert "couldn" in r.text and "unknown event" in r.text and "broken" not in host.enabled_ids()
        r = c.post("/settings/plugins/broken/uninstall", data={"_csrf": t})
        assert not (INSTALLED_DIR / "broken").exists()
        assert "Bundled plugins can&#39;t be removed" in c.post("/settings/plugins/clothing/uninstall", data={"_csrf": t}).text
        assert host.active("clothing")
        ok("a plugin that fails to load is reported and left off; installed plugins can be removed, bundled ones can't")

        # restart: enabled plugins load again
        before = sorted(host.enabled_ids())
    with TestClient(app) as c2:
        assert sorted(i for i, p in host.plugins.items() if p.loaded and host.active(i)) == before
        assert before == ["chatgpt", "clothing", "computers", "hello"], before
        ok(f"enabled plugins come back after a restart ({', '.join(before)})")
    print("PLUGINS ALL GOOD")


if __name__ == "__main__":
    main()
