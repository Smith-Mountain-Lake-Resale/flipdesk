"""Store-category sale tiers and Best Offer automation, against a fake eBay.

Run:  python tests/test_rules.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import timedelta

if "DATA_DIR" not in os.environ:
    _t = tempfile.mkdtemp()
    os.environ["DATA_DIR"] = _t + "/data"
    os.environ["CONFIG_DIR"] = _t + "/config"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services import ebay  # noqa: E402

NS = 'xmlns="urn:ebay:apis:eBLBaseComponents"'
CALLS: list[tuple[str, str]] = []
# what eBay currently has: item id -> {c1, c2, bo}
EBAY: dict[str, dict] = {}
REFUSE: dict[str, str] = {}      # item id -> error text for the next Revise that includes this marker
NEXT_ID = [120000000000]


def fake_trading(db, acct, call, inner):
    CALLS.append((call, inner))
    if call == "GetStore":
        return ET.fromstring(f"""<GetStoreResponse {NS}><Ack>Success</Ack><Store><CustomCategories>
          <CustomCategory><CategoryID>1</CategoryID><Name>Other</Name><Order>9</Order></CustomCategory>
          <CustomCategory><CategoryID>501</CategoryID><Name>Not on Sale</Name><Order>1</Order></CustomCategory>
          <CustomCategory><CategoryID>510</CategoryID><Name>10% Off</Name><Order>2</Order></CustomCategory>
          <CustomCategory><CategoryID>515</CategoryID><Name>15% Off</Name><Order>3</Order></CustomCategory>
          <CustomCategory><CategoryID>520</CategoryID><Name>20% Off</Name><Order>4</Order></CustomCategory>
          <CustomCategory><CategoryID>700</CategoryID><Name>Kitchen</Name><Order>5</Order>
            <ChildCategory><CategoryID>701</CategoryID><Name>Pyrex</Name><Order>1</Order></ChildCategory></CustomCategory>
        </CustomCategories></Store></GetStoreResponse>""")
    if call == "GetSellerList":
        items = "".join(
            f"<Item><ItemID>{iid}</ItemID><Storefront><StoreCategoryID>{v['c1'] or 0}</StoreCategoryID>"
            f"<StoreCategory2ID>{v['c2'] or 0}</StoreCategory2ID></Storefront>"
            f"<BestOfferDetails><BestOfferEnabled>{'true' if v['bo'] else 'false'}</BestOfferEnabled></BestOfferDetails></Item>"
            for iid, v in EBAY.items())
        return ET.fromstring(f"""<GetSellerListResponse {NS}><Ack>Success</Ack><ItemArray>{items}</ItemArray>
          <PaginationResult><TotalNumberOfPages>1</TotalNumberOfPages></PaginationResult></GetSellerListResponse>""")
    iid = re.search(r"<ItemID>(\d+)</ItemID>", inner).group(1)
    if call == "ReviseFixedPriceItem":
        for marker, err in list(REFUSE.items()):
            if iid in marker and marker.split(":")[1] in inner:
                raise ebay.EbayError(err)
        if m := re.search(r"<StoreCategoryID>(\d+)</StoreCategoryID>", inner):
            EBAY[iid]["c1"] = m.group(1)
        if m := re.search(r"<StoreCategory2ID>(\d+)</StoreCategory2ID>", inner):
            EBAY[iid]["c2"] = m.group(1)
        if "<BestOfferEnabled>true" in inner:
            EBAY[iid]["bo"] = True
        return ET.fromstring(f"<ReviseFixedPriceItemResponse {NS}><Ack>Success</Ack><ItemID>{iid}</ItemID></ReviseFixedPriceItemResponse>")
    if call == "EndFixedPriceItem":
        return ET.fromstring(f"<EndFixedPriceItemResponse {NS}><Ack>Success</Ack></EndFixedPriceItemResponse>")
    if call == "RelistFixedPriceItem":
        NEXT_ID[0] += 1
        new = str(NEXT_ID[0])
        old = EBAY.pop(iid)
        if m := re.search(r"<StoreCategory2ID>(\d+)</StoreCategory2ID>", inner):
            old["c2"] = m.group(1)
        EBAY[new] = old
        return ET.fromstring(f"<RelistFixedPriceItemResponse {NS}><Ack>Success</Ack><ItemID>{new}</ItemID></RelistFixedPriceItemResponse>")
    raise AssertionError(call)


ebay.trading = fake_trading


def tok(c, url):
    return re.search(r'name="_csrf" value="([^"]+)"', c.get(url).text).group(1)


def main():
    from app import settings
    from app.db import SessionLocal
    from app.models import AutomationLog, EbayAccount, Item, ItemEvent, Listing
    from app.services import automations, listing_rules
    from app.util import encrypt, utcnow

    now = utcnow()
    with TestClient(app) as c:
        t = tok(c, "/setup")
        c.post("/setup", data={"username": "admin", "password": "password123", "password2": "password123", "_csrf": t})
        with SessionLocal() as db:
            db.add(EbayAccount(username="seller", access_token=encrypt("x"), access_expires=now + timedelta(hours=1),
                               refresh_token=encrypt("y"), refresh_expires=now + timedelta(days=300)))

            def mk(iid, title, days, c1="700", c2="501", bo=False, price=50.0, renew_in=None, **item_kw):
                it = Item(title=title, cost=5.0, status="listed", listed_at=now - timedelta(days=days),
                          original_price=price, current_ebay_item_id=iid, **item_kw)
                db.add(it); db.flush()
                end = now + (renew_in if renew_in is not None else timedelta(days=12))
                db.add(Listing(ebay_item_id=iid, item_id=it.id, title=title, price=price, quantity=1, quantity_sold=0,
                               listing_type="FixedPriceItem", duration="GTC", status="active",
                               start_time=now - timedelta(days=days % 30), end_time=end))
                EBAY[iid] = {"c1": c1, "c2": c2, "bo": bo}
                return it

            mk("110000000001", "Pyrex bowl", 95, c2="501")                   # due: Not on Sale → 10%
            mk("110000000002", "Canon camera", 40, c2="510")                 # not due yet (40 < 90)
            mk("110000000003", "Levi jeans", 400, c2="520")                  # top tier: never moves
            mk("110000000004", "Fiesta plate", 200, c2="700")                # not a tier category: ignored
            mk("110000000005", "Opted out", 200, c2="501", tier_enabled=False, best_offer_enabled=False)
            mk("110000000006", "Has offers", 200, c2="515", bo=True)
            mk("110000000007", "Variation thing", 120, c2="510")             # eBay refuses Best Offer limits
            mk("110000000008", "Phone", 120, c2="501", c1="0")               # no primary; Best Offer not allowed
            db.commit()
            ids = {l.ebay_item_id: l.item_id for l in db.query(Listing)}

        # ---- load categories & configure via the web UI
        assert "Load my store categories" in c.get("/automations").text
        r = c.post("/automations/store-categories", data={"_csrf": tok(c, "/automations")})
        assert "Loaded 7 store categories" in r.text, r.text[:500]
        assert {"id": "701", "name": "Kitchen › Pyrex"} in listing_rules.store_categories()
        page = c.get("/automations").text
        assert "tier-editor" in page and "Not on Sale" in page
        t = tok(c, "/automations")
        r = c.post("/settings/tiers", data={"_csrf": t, "TIER_ENABLED": "on", "TIER_CATEGORIES": "501", "TIER_SLOT": "secondary",
                                            "TIER_DAYS": "90", "TIER_MODE": "as_soon_as_due", "TIER_MAX_PER_RUN": "100"})
        assert "at least two tiers" in r.text and not settings.get("TIER_ENABLED")
        c.post("/settings/tiers", data={"_csrf": t, "TIER_ENABLED": "on", "TIER_CATEGORIES": "501,510,999,515,510,520",
                                        "TIER_SLOT": "secondary", "TIER_DAYS": "90", "TIER_MODE": "as_soon_as_due",
                                        "TIER_MAX_PER_RUN": "100"})
        assert settings.get("TIER_CATEGORIES") == "501,510,515,520", settings.get("TIER_CATEGORIES")  # unknown + dupes dropped
        c.post("/settings/bestoffer", data={"_csrf": t, "BESTOFFER_ENABLED": "on", "BESTOFFER_AFTER_DAYS": "60",
                                            "BESTOFFER_AUTO_ACCEPT_PCT": "90", "BESTOFFER_AUTO_DECLINE_PCT": "70",
                                            "BESTOFFER_MAX_PER_RUN": "100"})
        assert settings.get("BESTOFFER_ENABLED") and settings.get("AUTOMATION_DRY_RUN")
        print("✓ store categories load from eBay (nested names); tiers saved in order, unknown/duplicate IDs dropped")

        # ---- dry run: logs only
        with SessionLocal() as db:
            print("  ", listing_rules.run_tiers(db), "|", listing_rules.run_best_offer(db))
            logs = [g.message for g in db.query(AutomationLog).filter_by(status="dry_run")]
        assert any("Would move “Pyrex bowl” from Not on Sale to 10% Off" in m for m in logs), logs
        assert any("Would turn on Best Offer for “Pyrex bowl” (auto-accept ≥ 45.00, auto-decline < 35.00)" in m for m in logs), logs
        assert not [x for x in CALLS if x[0] == "ReviseFixedPriceItem"]
        print("✓ dry run logs the moves and Best Offer limits without revising anything")

        page = c.get("/automations").text
        assert "Next tier moves" in page and "4 due now" in page and "in 50d" in page, re.findall(r"due now|in \d+d", page)
        assert "Ready for Best Offer" in page and "$45.00" in page

        # ---- live run
        settings.set_one(SessionLocal(), "AUTOMATION_DRY_RUN", "false")
        REFUSE["110000000007:BestOfferAutoAcceptPrice"] = "[21919] Auto accept not allowed for this listing"
        REFUSE["110000000008:BestOfferEnabled"] = "[21916] Best Offer is not available in this category"
        with SessionLocal() as db:
            msg = listing_rules.run_tiers(db)
            assert msg.startswith("4 moved"), msg
            msg = listing_rules.run_best_offer(db)
        assert EBAY["110000000001"] == {"c1": "700", "c2": "510", "bo": True}, EBAY["110000000001"]   # primary kept
        assert EBAY["110000000002"]["c2"] == "510" and EBAY["110000000003"]["c2"] == "520" and EBAY["110000000004"]["c2"] == "700"
        assert EBAY["110000000005"] == {"c1": "700", "c2": "501", "bo": False}          # per-item switches respected
        assert EBAY["110000000006"]["c2"] == "520" and EBAY["110000000007"]["c2"] == "515"
        assert EBAY["110000000008"]["c1"] == "1" and EBAY["110000000008"]["c2"] == "510"   # no primary → store's "Other"
        assert EBAY["110000000007"]["bo"] is True and EBAY["110000000008"]["bo"] is False
        rev = [i for k, i in CALLS if k == "ReviseFixedPriceItem" and "110000000001" in i and "Storefront" in i][0]
        assert "<StoreCategoryID>700</StoreCategoryID><StoreCategory2ID>510</StoreCategory2ID>" in rev
        assert "StartPrice" not in "".join(i for k, i in CALLS if k == "ReviseFixedPriceItem")   # never touches price
        with SessionLocal() as db:
            it = db.get(Item, ids["110000000001"])
            assert it.tier_since and (utcnow() - it.tier_since).seconds < 60
            ev = [e.detail for e in db.query(ItemEvent).filter_by(item_id=it.id)]
            assert "Sale tier Not on Sale → 10% Off (revised)" in ev and any("Best Offer turned on — auto-accept ≥ 45.00" in e for e in ev), ev
            logs = {g.ebay_item_id: (g.status, g.message) for g in db.query(AutomationLog).filter_by(action="best_offer").filter(AutomationLog.status != "dry_run")}
            assert logs["110000000007"][0] == "ok" and "refused the automatic accept/decline" in logs["110000000007"][1]
            assert logs["110000000008"][0] == "error" and "not available in this category" in logs["110000000008"][1]
            assert "110000000006" not in logs and "110000000002" not in logs     # already on / too young (40 < 60)
            # second run: nothing left to do (it isn't due again for 90 days)
            CALLS.clear()
            listing_rules.refresh_listing_details(db, max_age_minutes=0)
            assert listing_rules.run_tiers(db).startswith("0 moved")
        print("✓ live: tier move changes only the secondary category (primary kept, price untouched); clock restarts")
        print("✓ Best Offer on with limits; retried without limits when eBay refuses them; per-item opt-out; errors logged")

        # ---- a listing moved by hand in Seller Hub restarts its clock
        with SessionLocal() as db:
            it = db.get(Item, ids["110000000002"])
            assert listing_rules.tier_plan(it.listings[0])["days_left"] == 50
            EBAY["110000000002"]["c2"] = "515"
            listing_rules.refresh_listing_details(db, max_age_minutes=0)
            db.refresh(it)
            p = listing_rules.tier_plan(it.listings[0])
            assert p["current"] == "515" and p["next"] == "520" and p["days_left"] == 90, p
            assert any("changed on eBay: 10% Off → 15% Off" in e.detail for e in db.query(ItemEvent).filter_by(item_id=it.id))
        print("✓ moving a listing yourself in Seller Hub is noticed and restarts its 90 days")

        # ---- relist mode: tier changes at end & relist, and ladder listings are never repriced
        with SessionLocal() as db:
            settings.set_many(db, {"TIER_MODE": "at_relist", "RELIST_ENABLED": "true", "REPRICE_ENABLED": "true",
                                   "REPRICE_PERCENT": "10", "REPRICE_AFTER_DAYS": "0", "RELIST_MIN_AGE_DAYS": "0",
                                   "RELIST_SKIP_WATCHERS": "0"})
            # make two listings renew within the hour: one on the ladder and due, one not on the ladder
            for iid in ("110000000003", "110000000004"):
                l = db.query(Listing).filter_by(ebay_item_id=iid).one()
                l.end_time = utcnow() + timedelta(minutes=30)
            pyrex = db.query(Listing).filter_by(ebay_item_id="110000000001").one()
            pyrex.end_time = utcnow() + timedelta(minutes=30)
            pyrex.item.tier_since = utcnow() - timedelta(days=91)                 # due again (10% → 15%)
            db.commit()
            assert listing_rules.run_tiers(db).startswith("1 listing(s) due — tiers move when end & relist runs")
            assert automations.reprice_target(pyrex.item, pyrex) is None            # ladder listing: no price cut
            print("  ", automations.run_relist(db))
            new = db.query(Listing).filter_by(previous_ebay_item_id="110000000001").one()
            assert new.store_cat2_id == "515" and new.price == 50.0 and new.best_offer is True
            assert EBAY[new.ebay_item_id]["c2"] == "515"
            relist_xml = [i for k, i in CALLS if k == "RelistFixedPriceItem" and "110000000001" in i][0]
            assert "<StoreCategory2ID>515</StoreCategory2ID>" in relist_xml and "StartPrice" not in relist_xml
            levi = db.query(Listing).filter_by(previous_ebay_item_id="110000000003").one()
            assert levi.price == 50.0 and levi.store_cat2_id == "520"                # top tier: relisted, no reprice
            fiesta = db.query(Listing).filter_by(previous_ebay_item_id="110000000004").one()
            assert fiesta.price == 45.0                                              # not on the ladder: normal reprice
            assert "Sale tier 10% Off → 15% Off (at relist)" in [e.detail for e in db.query(ItemEvent).filter_by(item_id=new.item_id)]
        print("✓ at_relist mode: tier moves in the relist call instead of a price drop; non-ladder listings still reprice")

        # ---- pages & item form switches
        assert c.get("/automations").status_code == 200
        r = c.get(f"/inventory/{ids['110000000005']}/edit").text
        assert 'name="tier_enabled"' in r and 'name="best_offer_enabled"' in r
        assert not re.search(r'name="tier_enabled"\s+checked', r)
    print("RULES ALL GOOD")


if __name__ == "__main__":
    main()
