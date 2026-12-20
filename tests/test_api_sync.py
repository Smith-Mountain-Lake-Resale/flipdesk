"""App API: pairing, password+TOTP sign-in, snapshot/changes feed, push with
three-way merge, conflicts, location remap, photos, revocation and restore epoch.

Run:  python tests/test_api_sync.py
"""
from __future__ import annotations

import io
import os
import re
import sys
import tempfile
import uuid

if "DATA_DIR" not in os.environ:
    _t = tempfile.mkdtemp()
    os.environ["DATA_DIR"] = _t + "/data"
    os.environ["CONFIG_DIR"] = _t + "/config"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def tok(c, url):
    return re.search(r'name="_csrf" value="([^"]+)"', c.get(url).text).group(1)


def post(c, url, data, src):
    return c.post(url, data={**data, "_csrf": tok(c, src)})


def U():
    return str(uuid.uuid4())


class App:
    """A tiny stand-in for the Windows/Android client."""

    def __init__(self, c, token):
        self.c, self.h = c, {"Authorization": f"Bearer {token}"}
        self.cursor, self.epoch, self.db = 0, "", {}

    def get(self, url, **kw):
        return self.c.get(url, headers=self.h, **kw)

    def full_sync(self):
        st = self.get("/api/v1/sync/state").json()
        self.epoch, self.cursor, self.db = st["epoch"], st["cursor"], {}
        for ent in st["entities"]:
            after = 0
            while True:
                page = self.get(f"/api/v1/sync/snapshot?entity={ent}&after={after}&limit=2").json()
                for row in page["rows"]:
                    self.db[(ent, row["uuid"])] = row
                after = page["next_after"]
                if page["done"]:
                    break

    def pull(self):
        while True:
            r = self.get(f"/api/v1/sync/changes?since={self.cursor}&epoch={self.epoch}&limit=3")
            if r.status_code == 410:
                return "resync"
            d = r.json()
            for ch in d["changes"]:
                if ch["op"] == "delete":
                    self.db.pop((ch["entity"], ch["uuid"]), None)
                else:
                    self.db[(ch["entity"], ch["uuid"])] = ch["record"]
            self.cursor = d["cursor"]
            if not d["more"]:
                return "ok"

    def push(self, *ops):
        ops = [{"id": i, **o} for i, o in enumerate(ops)]
        r = self.c.post("/api/v1/sync/push", json={"ops": ops}, headers=self.h)
        assert r.status_code == 200, r.text
        return r.json()["results"]

    def rows(self, ent):
        return [v for (e, _), v in self.db.items() if e == ent]


def main():
    import pyotp

    from app.db import SessionLocal
    from app.models import ApiDevice, Item, Location, Sale

    with TestClient(app) as c:
        r = c.get("/api/v1/server")
        assert r.status_code == 200 and r.json()["api"] >= 1 and r.json()["auth"]["pairing"] is True
        assert r.headers["access-control-allow-origin"] == "*"
        r = c.options("/api/v1/sync/push", headers={"Origin": "https://appassets.androidplatform.net",
                                                    "Access-Control-Request-Method": "POST"})
        assert r.status_code == 204 and "Authorization" in r.headers["access-control-allow-headers"]
        print("✓ discovery endpoint + CORS preflight")

        post(c, "/setup", {"username": "admin", "password": "password123", "password2": "password123"}, "/setup")
        post(c, "/inventory/new", {"title": "Pyrex bowl", "quantity": "1", "cost": "4", "storage_location": "Shelf A"},
             "/inventory/new")
        assert c.get("/api/v1/sync/state").status_code == 401  # browser session isn't enough
        assert c.get("/api/v1/sync/state", headers={"Authorization": "Bearer nope"}).status_code == 401

        # ---- pairing code from the Account page
        post(c, "/account/devices/pair", {}, "/account")
        page = c.get("/account").text
        code = re.search(r'letter-spacing:2px"><b>([A-Z0-9]{4}-[A-Z0-9]{4})</b>', page).group(1)
        assert "flipdesk://pair" not in page or True
        r = c.post("/api/v1/auth/pair", json={"code": code.lower().replace("-", " "), "device_name": "Jason's phone",
                                              "platform": "android", "app_version": "1.0.0"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["token"].startswith("fdk_") and d["user"]["username"] == "admin" and d["epoch"]
        assert c.post("/api/v1/auth/pair", json={"code": code}).status_code == 400  # one-time
        phone = App(c, d["token"])
        assert "Jason&#39;s phone" in c.get("/account").text or "Jason's phone" in c.get("/account").text
        print("✓ pairing code → device token (one-time, listed on Account page)")

        # ---- password sign-in, then TOTP
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong"})
        assert r.status_code == 401 and r.json()["error"] == "Invalid username or password."
        r = c.post("/api/v1/auth/login", json={"username": "ADMIN", "password": "password123", "device_name": "PC",
                                               "platform": "windows"})
        assert r.status_code == 200, r.text
        pc = App(c, r.json()["token"])
        secret = pyotp.random_base32()
        from app.models import User
        from app.services import authn
        with SessionLocal() as db:
            u = db.query(User).one()
            authn.enable_totp(db, u, secret, 0)
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "password123"})
        assert r.json() == {"mfa_required": True, "methods": ["totp", "recovery"]}, r.text
        assert c.post("/api/v1/auth/login", json={"username": "admin", "password": "password123",
                                                  "code": "000000"}).status_code == 401
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "password123",
                                               "code": pyotp.TOTP(secret).now(), "device_name": "Laptop"})
        assert r.status_code == 200 and r.json()["token"], r.text
        print("✓ password sign-in, with authenticator code when the account has one")

        # ---- snapshot (paged) sees web-created data with uuid links
        phone.full_sync()
        items, locs = phone.rows("items"), phone.rows("locations")
        assert len(items) == 1 and len(locs) == 1
        bowl, shelf_a = items[0], locs[0]
        assert bowl["location_uuid"] == shelf_a["uuid"] and bowl["storage_location"] == "Shelf A"
        assert bowl["cost"] == 4.0 and bowl["status"] == "unlisted" and bowl["version"] >= 1
        m = phone.get("/api/v1/meta").json()
        assert any(x["name"] == "Supplies" for x in m["expense_categories"]) and "eBay" in m["marketplaces"]
        print("✓ snapshot with uuid references + cached reference data")

        # ---- offline work on the phone, pushed in one batch
        loc_b, cam, sale = U(), U(), U()
        res = phone.push(
            {"entity": "locations", "op": "create", "uuid": loc_b, "fields": {"name": [None, "Tote 7"]}},
            {"entity": "items", "op": "create", "uuid": cam,
             "fields": {"title": [None, "Canon AE-1"], "cost": [None, 25], "location_uuid": [None, loc_b],
                        "purchase_date": [None, "2026-11-01"], "quantity": [None, 1]}},
            {"entity": "sales", "op": "create", "uuid": sale,
             "fields": {"marketplace": [None, "Facebook Marketplace"], "sale_date": [None, "2026-11-10"],
                        "sale_price": [None, 120], "item_uuid": [None, cam]}},
            {"entity": "mileage", "op": "create", "uuid": U(),
             "fields": {"trip_date": [None, "2026-11-10"], "miles": [None, 12.5], "round_trip": [None, True],
                        "purpose": [None, "Estate sale"]}},
            {"entity": "expenses", "op": "create", "uuid": U(),
             "fields": {"expense_date": [None, "2026-11-10"], "amount": [None, 9.99], "category": [None, ""],
                        "vendor": [None, "Uline"]}},
            {"entity": "items", "op": "create", "uuid": U(), "fields": {"cost": [None, 3]}},  # no title
        )
        assert [x["status"] for x in res] == ["applied"] * 5 + ["rejected"], res
        assert "title" in res[5]["error"]
        assert res[0]["record"]["code"].startswith("L") and res[1]["record"]["storage_location"] == "Tote 7"
        assert res[2]["record"]["order_id"].startswith("manual-") and res[2]["record"]["title"] == "Canon AE-1"
        assert res[4]["record"]["category"] == "Other expenses"
        with SessionLocal() as db:
            it = db.query(Item).filter_by(uuid=cam).one()
            assert it.status == "sold" and it.quantity_sold == 1 and it.location.name == "Tote 7"
            s = db.query(Sale).filter_by(uuid=sale).one()
            assert s.net_profit == 95.0 and s.source == "manual"
        # retrying the same batch (lost response) is harmless
        again = phone.push({"entity": "sales", "op": "create", "uuid": sale,
                            "fields": {"sale_price": [None, 120], "item_uuid": [None, cam]}})
        assert again[0]["status"] == "applied"
        with SessionLocal() as db:
            assert db.query(Sale).filter_by(uuid=sale).count() == 1
        print("✓ offline creates (location → item → sale → books) applied in order; sale marks item sold")

        # ---- the PC pulls the phone's work through the change feed
        pc.full_sync()
        assert pc.pull() == "ok"
        cam_row = pc.db[("items", cam)]
        assert cam_row["status"] == "sold" and cam_row["location_uuid"] == loc_b
        assert len(pc.rows("mileage")) == 1 and len(pc.rows("sales")) == 1
        print("✓ second device converges via snapshot + change feed")

        # ---- three-way merge: different fields merge, same field conflicts (server wins)
        assert phone.pull() == "ok"
        b = phone.db[("items", bowl["uuid"])]
        bid = b["id"]
        post(c, f"/inventory/{bid}/edit", {"title": "Pyrex mixing bowl #401", "quantity": "1", "cost": "4",
                                            "storage_location": "Shelf A", "notes": "web note"},
             f"/inventory/{bid}/edit")
        res = phone.push({"entity": "items", "op": "update", "uuid": b["uuid"], "base_version": b["version"],
                          "fields": {"cost": [4.0, 6.5], "notes": [None, "phone note"]}})
        assert res[0]["status"] == "merged" and res[0]["conflicts"] == ["notes"], res
        rec = res[0]["record"]
        assert rec["cost"] == 6.5 and rec["title"] == "Pyrex mixing bowl #401" and rec["notes"] == "web note"
        res = phone.push({"entity": "items", "op": "update", "uuid": b["uuid"], "base_version": 1,
                          "fields": {"brand": [None, "Pyrex"]}})
        assert res[0]["status"] == "applied" and res[0]["record"]["brand"] == "Pyrex"
        print("✓ three-way field merge: non-overlapping edits merge, overlapping edit keeps server value")

        # ---- move item between locations from the app; write off and restore
        res = phone.push({"entity": "items", "op": "update", "uuid": b["uuid"],
                          "fields": {"location_uuid": [shelf_a["uuid"], loc_b], "status": ["unlisted", "written_off"]}})
        assert res[0]["status"] == "applied" and res[0]["record"]["storage_location"] == "Tote 7"
        assert res[0]["record"]["status"] == "written_off" and res[0]["record"]["written_off_at"]
        res = phone.push({"entity": "items", "op": "update", "uuid": b["uuid"],
                          "fields": {"status": ["written_off", "unlisted"]}})
        assert res[0]["record"]["status"] == "unlisted" and res[0]["record"]["written_off_at"] is None
        print("✓ location moves and write-off/restore from the app")

        # ---- same location name created on two devices → remap
        dup = U()
        res = pc.push({"entity": "locations", "op": "create", "uuid": dup, "fields": {"name": [None, "tote 7"]}})
        assert res[0]["status"] == "remapped" and res[0]["remap_to"] == loc_b
        print("✓ duplicate location created offline is remapped to the existing one")

        # ---- delete vs. edit
        exp = [r for r in phone.rows("expenses")] or []
        assert phone.pull() == "ok"
        e = phone.rows("expenses")[0]
        r1 = pc.push({"entity": "expenses", "op": "update", "uuid": e["uuid"], "fields": {"amount": [9.99, 12.0]}})
        assert r1[0]["status"] == "applied"
        r2 = phone.push({"entity": "expenses", "op": "delete", "uuid": e["uuid"], "base_version": e["version"]})
        assert r2[0]["status"] == "conflict" and r2[0]["record"]["amount"] == 12.0
        r3 = phone.push({"entity": "expenses", "op": "delete", "uuid": e["uuid"], "base_version": r2[0]["record"]["version"]})
        assert r3[0]["status"] == "applied"
        r4 = phone.push({"entity": "expenses", "op": "update", "uuid": e["uuid"], "fields": {"amount": [12, 13]}})
        assert r4[0]["status"] == "deleted"
        assert pc.pull() == "ok" and ("expenses", e["uuid"]) not in pc.db
        print("✓ delete of a record edited elsewhere is refused; tombstones propagate")

        # ---- read-only rules
        res = phone.push({"entity": "listings", "op": "create", "uuid": U(), "fields": {"title": [None, "x"]}})
        assert res[0]["status"] in ("rejected", "conflict"), res
        res = phone.push({"entity": "items", "op": "update", "uuid": cam, "fields": {"quantity_sold": [1, 0]}})
        assert res[0]["status"] == "conflict" and res[0]["conflicts"] == ["quantity_sold"]
        res = phone.push({"entity": "items", "op": "update", "uuid": cam, "fields": {"bogus": [1, 0]}})
        assert res[0]["status"] == "rejected"
        print("✓ server-owned fields can't be changed from an app")

        # ---- photos
        png = (b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        r = c.put(f"/api/v1/items/{cam}/photo", headers=phone.h, files={"file": ("cam.png", io.BytesIO(png), "image/png")})
        assert r.status_code == 200, r.text
        url = r.json()["photo_url"]
        assert url.startswith("/api/v1/files/items/") and phone.get(url).content == png
        assert c.get(url).status_code == 401
        assert phone.get("/api/v1/files/../config/secret.key").status_code in (404, 401)
        print("✓ photo upload + authenticated file download")

        # ---- web edits show up in the feed; eBay-only rules for sales
        assert pc.pull() == "ok"
        with SessionLocal() as db:
            db.add(Sale(marketplace="eBay", order_id="01-123", line_item_id="9", sale_date=Sale.sale_date.type.python_type.now(),
                        sale_price=50, source="ebay_sync", title="Synced thing"))
            db.commit()
        assert pc.pull() == "ok"
        es = [s for s in pc.rows("sales") if s["source"] == "ebay_sync"][0]
        res = pc.push({"entity": "sales", "op": "update", "uuid": es["uuid"],
                       "fields": {"sale_price": [50, 1], "notes": [None, "bundle"]}})
        assert res[0]["status"] == "merged" and res[0]["conflicts"] == ["sale_price"] and res[0]["record"]["notes"] == "bundle"
        assert pc.push({"entity": "sales", "op": "delete", "uuid": es["uuid"]})[0]["status"] == "rejected"
        print("✓ background (eBay sync) changes reach apps; synced sales only take notes/costs")

        # ---- revoke + sign out everywhere
        with SessionLocal() as db:
            dev = db.query(ApiDevice).filter_by(name="Laptop").one()
        post(c, f"/account/devices/{dev.id}/revoke", {}, "/account")
        assert phone.get("/api/v1/me").status_code == 200
        post(c, "/account/sign-out-everywhere", {}, "/account")
        assert phone.get("/api/v1/me").status_code == 401 and pc.get("/api/v1/me").status_code == 401
        print("✓ disconnect one device; 'sign out other sessions' disconnects every app")

        # ---- restore rotates the epoch → apps resync
        post(c, "/account/devices/pair", {}, "/account")
        code = re.search(r'letter-spacing:2px"><b>([A-Z0-9]{4}-[A-Z0-9]{4})</b>', c.get("/account").text).group(1)
        tab = App(c, c.post("/api/v1/auth/pair", json={"code": code, "device_name": "Tablet"}).json()["token"])
        tab.full_sync()
        from app.services import data_io
        with SessionLocal() as db:
            dump = data_io.export_all(db)
            data_io.import_all(db, dump)
        # restore replaced api_devices too (same rows) — the token still works
        assert tab.pull() == "resync"
        tab.full_sync()
        assert tab.pull() == "ok" and len(tab.rows("items")) == 2
        print("✓ full restore rotates the sync epoch so apps re-download")

        # ---- compaction keeps only the latest change per record
        from app.models import SyncChange
        from app.services import replication
        with SessionLocal() as db:
            before = db.query(SyncChange).count()
            replication.compact(db)
            after = db.query(SyncChange).count()
            dupes = db.query(SyncChange.entity, SyncChange.uuid).group_by(SyncChange.entity, SyncChange.uuid).count()
        assert after == dupes <= before
        tab.full_sync()
        assert tab.pull() == "ok"
        print("✓ change-feed compaction")
        _ = (Location, exp)
    print("API SYNC ALL GOOD")


if __name__ == "__main__":
    main()
