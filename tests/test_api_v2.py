"""Apps API additions in 1.8: sale-tier / Best Offer fields, store categories in /meta,
linking a listing from an app, and one-time print links for label / count-sheet PDFs.

Run:  python tests/test_api_v2.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from datetime import timedelta

if "DATA_DIR" not in os.environ:
    _t = tempfile.mkdtemp()
    os.environ["DATA_DIR"] = _t + "/data"
    os.environ["CONFIG_DIR"] = _t + "/config"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def tok(c, url):
    return re.search(r'name="_csrf" value="([^"]+)"', c.get(url).text).group(1)


def main():
    from app import settings
    from app.db import SessionLocal
    from app.models import Item, Listing, Location
    from app.util import utcnow

    with TestClient(app) as c:
        c.post("/setup", data={"username": "admin", "password": "password123", "password2": "password123",
                               "_csrf": tok(c, "/setup")})
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "password123", "device_name": "PC"})
        H = {"Authorization": f"Bearer {r.json()['token']}"}
        assert r.json()["server"]["api"] == 2
        now = utcnow()
        with SessionLocal() as db:
            settings.set_many(db, {"STORE_CATEGORIES": json.dumps([{"id": "501", "name": "Not on Sale"}, {"id": "510", "name": "10% Off"}]),
                                   "TIER_CATEGORIES": "501,510", "TIER_ENABLED": "true", "BESTOFFER_ENABLED": "true",
                                   "BESTOFFER_AFTER_DAYS": "45"})
            shelf = Location(name="Shelf A", code="L0001"); db.add(shelf)
            real = Item(title="Pyrex bowl", cost=4, status="unlisted"); db.add(real)
            ph = Item(title="Pyrex Bowl 403", status="listed"); db.add(ph); db.flush()
            db.add(Listing(ebay_item_id="110000000001", item_id=ph.id, title="Pyrex Bowl 403", price=40, status="active",
                           store_cat_id="700", store_cat2_id="501", best_offer=False, start_time=now - timedelta(days=5)))
            db.commit()
            real_u, ph_id, shelf_u = real.uuid, ph.id, shelf.uuid

        m = c.get("/api/v1/meta", headers=H).json()
        assert m["store_categories"][1] == {"id": "510", "name": "10% Off"}
        a = m["automations"]
        assert a["tiers"] == {"enabled": True, "ids": ["501", "510"], "slot": "secondary", "days": 90, "mode": "as_soon_as_due"}
        assert a["best_offer"]["enabled"] and a["best_offer"]["after_days"] == 45 and a["dry_run"] is True
        assert ["4x6-4", m["print"]["label_layouts"][0][1]] == m["print"]["label_layouts"][0] and m["print"]["recon_scopes"][1][0] == "stock"
        lst = c.get("/api/v1/sync/snapshot?entity=listings", headers=H).json()["rows"][0]
        assert lst["store_cat2_id"] == "501" and lst["best_offer"] is False and lst["duration"] is None
        it = [x for x in c.get("/api/v1/sync/snapshot?entity=items", headers=H).json()["rows"] if x["uuid"] == real_u][0]
        assert it["tier_enabled"] is True and it["best_offer_enabled"] is True and it["tier_since"] is None
        res = c.post("/api/v1/sync/push", headers=H, json={"ops": [{"id": 1, "entity": "items", "op": "update", "uuid": real_u,
                     "fields": {"tier_enabled": [True, False], "best_offer_enabled": [True, False]}}]}).json()["results"][0]
        assert res["status"] == "applied" and res["record"]["tier_enabled"] is False
        print("✓ /meta carries store categories + automation settings; tier / Best Offer fields sync both ways")

        r = c.post("/api/v1/actions/link", headers=H, json={"item_uuid": real_u, "ebay_item_id": "110000000001"})
        assert r.status_code == 200 and "merged" in r.json()["message"], r.text
        assert r.json()["listing"]["item_uuid"] == real_u and r.json()["item"]["current_ebay_item_id"] == "110000000001"
        with SessionLocal() as db:
            assert db.get(Item, ph_id) is None
        ch = c.get("/api/v1/sync/changes?since=0", headers=H).json()["changes"]
        assert any(x["op"] == "delete" and x["entity"] == "items" for x in ch)
        assert c.post("/api/v1/actions/link", headers=H, json={"item_uuid": real_u, "ebay_item_id": "9"}).status_code == 404
        assert c.post("/api/v1/actions/link", json={"item_uuid": real_u, "ebay_item_id": "110000000001"}).status_code == 401
        print("✓ link a listing from the app (auto-created item merged; tombstone reaches the feed)")

        r = c.post("/api/v1/print-link", headers=H, json={"kind": "labels", "locations": [shelf_u], "layout": "4x6-4"})
        assert r.status_code == 200, r.text
        url = r.json()["url"]
        assert re.match(r"http://testserver/print/[\w-]{20,}$", url), url
        with TestClient(app) as anon:                       # the system browser has no session or token
            pdf = anon.get(url.replace("http://testserver", ""))
            assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-" and "labels" in pdf.headers["content-disposition"]
            r = c.post("/api/v1/print-link", headers=H, json={"kind": "reconcile", "scope": "all", "locations": [shelf_u]})
            pdf = anon.get(r.json()["url"].replace("http://testserver", ""))
            assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-" and "reconciliation" in pdf.headers["content-disposition"]
            assert anon.get("/print/not-a-token").status_code == 404
            assert anon.get("/locations/labels.pdf?all=1", follow_redirects=False).status_code in (303, 307)  # still protected
        assert c.post("/api/v1/print-link", headers=H, json={"kind": "labels", "locations": []}).status_code == 400
        assert c.post("/api/v1/print-link", json={"kind": "labels", "locations": "all"}).status_code == 401
        print("✓ one-time print links open label and count-sheet PDFs in a browser without signing in")
    print("API V2 ALL GOOD")


if __name__ == "__main__":
    main()
