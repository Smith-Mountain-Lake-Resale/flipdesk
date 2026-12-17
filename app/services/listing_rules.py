"""Listing rules that revise a live listing as it ages.

* Store-category sale tiers: move a listing up an ordered ladder of eBay Store categories
  ("Not on Sale" → "10% Off" → "15% Off" …) every N days. Markdown sale events attached to
  those categories then show the strike-through "was / now" price; the listing price itself
  is never touched.
* Best Offer: turn on Best Offer once a listing is N days old, optionally with automatic
  accept / decline limits.

Both read the listings' current store categories and Best Offer state from eBay
(GetSellerList), so changes made by hand in Seller Hub are noticed and respected.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from .. import settings
from ..models import AutomationLog, Item, Listing
from ..util import utcnow
from . import ebay
from .sync import NS, account, add_event, text


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _log(db: Session, action: str, status: str, msg: str, lst: Listing | None = None) -> None:
    db.add(AutomationLog(action=action, status=status, message=msg,
                         ebay_item_id=lst.ebay_item_id if lst else None, item_id=lst.item_id if lst else None))
    db.commit()


# ================================================================== store categories
def store_categories() -> list[dict]:
    """Cached [{id, name}] of the seller's eBay Store categories (flattened, 'Parent › Child')."""
    cats = settings.get("STORE_CATEGORIES")
    return cats if isinstance(cats, list) else []


def category_name(cid: str | None) -> str:
    if not cid:
        return "—"
    for c in store_categories():
        if c["id"] == str(cid):
            return c["name"]
    return "Other" if str(cid) == "1" else f"category #{cid}"


def load_store_categories(db: Session) -> list[dict]:
    """Fetch the store's custom categories from eBay (GetStore) and cache them."""
    acct = account(db)
    if not acct:
        raise ebay.EbayError("eBay is not connected")
    root = ebay.trading(db, acct, "GetStore", "<CategoryStructureOnly>true</CategoryStructureOnly>")
    out: list[dict] = []

    def walk(parent, prefix: str) -> None:
        kids = [k for k in list(parent) if k.tag in (NS + "CustomCategory", NS + "ChildCategory")]
        kids.sort(key=lambda k: int(text(k, "Order", "0") or 0))
        for k in kids:
            name = (text(k, "Name") or "").strip()
            full = f"{prefix} › {name}" if prefix else name
            out.append({"id": text(k, "CategoryID"), "name": full})
            walk(k, full)

    cc = root.find(f"{NS}Store/{NS}CustomCategories")
    if cc is not None:
        walk(cc, "")
    settings.set_one(db, "STORE_CATEGORIES", json.dumps(out))
    return out


# ================================================================== refresh from eBay
def refresh_listing_details(db: Session, acct=None, max_age_minutes: int = 60) -> int:
    """Read every active listing's store categories and Best Offer state (GetSellerList).

    Skipped if it ran in the last `max_age_minutes`. When a listing's tier category changed and
    FlipDesk didn't do it, the item's "in this tier since" clock restarts today."""
    acct = acct or account(db)
    if not acct:
        return 0
    now = utcnow()
    newest = db.query(Listing.store_info_at).filter(Listing.status == "active", Listing.store_info_at.isnot(None)) \
        .order_by(Listing.store_info_at.desc()).first()
    stale = db.query(Listing.id).filter(Listing.status == "active", Listing.store_info_at.is_(None)).first()
    if max_age_minutes and newest and newest[0] > now - timedelta(minutes=max_age_minutes) and not stale:
        return 0
    slot = _slot_attr()
    tiers = set(tier_ids())
    page, pages, n = 1, 1, 0
    while page <= pages and page <= 100:
        root = ebay.trading(db, acct, "GetSellerList", (
            f"<EndTimeFrom>{_iso(now - timedelta(hours=1))}</EndTimeFrom>"
            f"<EndTimeTo>{_iso(now + timedelta(days=119))}</EndTimeTo>"
            "<DetailLevel>ReturnAll</DetailLevel>"
            f"<Pagination><EntriesPerPage>200</EntriesPerPage><PageNumber>{page}</PageNumber></Pagination>"
            "<OutputSelector>ItemArray.Item.ItemID</OutputSelector>"
            "<OutputSelector>ItemArray.Item.Storefront</OutputSelector>"
            "<OutputSelector>ItemArray.Item.BestOfferDetails</OutputSelector>"
            "<OutputSelector>PaginationResult</OutputSelector>"))
        pages = int(text(root, "PaginationResult/TotalNumberOfPages", "1") or 1)
        arr = root.find(NS + "ItemArray")
        for el in (arr if arr is not None else []):
            lst = db.query(Listing).filter_by(ebay_item_id=text(el, "ItemID")).first()
            if lst is None:
                continue
            c1, c2 = text(el, "Storefront/StoreCategoryID"), text(el, "Storefront/StoreCategory2ID")
            c1 = None if c1 in (None, "", "0") else c1
            c2 = None if c2 in (None, "", "0") else c2
            old = getattr(lst, slot)
            if lst.store_info_at is not None and old != (c1 if slot == "store_cat_id" else c2) and lst.item:
                new_val = c1 if slot == "store_cat_id" else c2
                if new_val in tiers:     # moved by hand (in Seller Hub): its time in the new tier starts now
                    lst.item.tier_since = now
                    add_event(db, lst.item, "store_category",
                              f"Store category changed on eBay: {category_name(old)} → {category_name(new_val)}",
                              lst.ebay_item_id)
            lst.store_cat_id, lst.store_cat2_id = c1, c2
            lst.best_offer = (text(el, "BestOfferDetails/BestOfferEnabled") or "").lower() == "true"
            lst.store_info_at = now
            n += 1
        db.commit()
        page += 1
    return n


# ================================================================== tiers
def tier_ids() -> list[str]:
    raw = settings.get("TIER_CATEGORIES") or ""
    return [x.strip() for x in str(raw).split(",") if x.strip()]


def _slot_attr() -> str:
    return "store_cat_id" if settings.get("TIER_SLOT") == "primary" else "store_cat2_id"


def _age_start(item: Item | None, lst: Listing) -> datetime | None:
    return (item.listed_at if item else None) or lst.start_time


def in_ladder(lst: Listing) -> bool:
    """Is this listing managed by the tier ladder (so it must not be repriced)?"""
    if not settings.get("TIER_ENABLED") or (lst.item is not None and not lst.item.tier_enabled):
        return False
    return getattr(lst, _slot_attr()) in tier_ids()


def tier_plan(lst: Listing) -> dict | None:
    """Where this listing is on the ladder and when it moves next. None = not on the ladder."""
    if not settings.get("TIER_ENABLED") or lst.status != "active":
        return None
    item = lst.item
    if item is not None and not item.tier_enabled:
        return None
    if (lst.listing_type or "FixedPriceItem") != "FixedPriceItem":
        return None
    ids = tier_ids()
    cur = getattr(lst, _slot_attr())
    if cur not in ids:
        return None
    idx = ids.index(cur)
    if idx >= len(ids) - 1:
        return {"current": cur, "next": None, "due": None, "days_left": None, "top": True}
    since = (item.tier_since if item else None) or _age_start(item, lst)
    days = int(settings.get("TIER_DAYS") or 90)
    due = (since + timedelta(days=days)) if since else utcnow()
    left = (due - utcnow()).total_seconds() / 86400
    return {"current": cur, "next": ids[idx + 1], "due": due, "days_left": max(0, int(left + 0.999)),
            "is_due": left <= 0, "since": since, "top": False}


def tier_due(lst: Listing) -> str | None:
    """The category to move to now, if the listing is due."""
    p = tier_plan(lst)
    return p["next"] if p and p.get("is_due") else None


def storefront_xml(lst: Listing, new_cat: str) -> str:
    """<Storefront> for a revise/relist that changes only the tier slot, keeping the other one."""
    if _slot_attr() == "store_cat2_id":
        c1 = lst.store_cat_id or "1"   # 1 = the store's built-in "Other" category
        return (f"<Storefront><StoreCategoryID>{c1}</StoreCategoryID>"
                f"<StoreCategory2ID>{new_cat}</StoreCategory2ID></Storefront>")
    c2 = f"<StoreCategory2ID>{lst.store_cat2_id}</StoreCategory2ID>" if lst.store_cat2_id and lst.store_cat2_id != new_cat else ""
    return f"<Storefront><StoreCategoryID>{new_cat}</StoreCategoryID>{c2}</Storefront>"


def apply_tier_change(db: Session, lst: Listing, new_cat: str, how: str) -> None:
    """Record a tier move FlipDesk made (after eBay accepted it)."""
    old = getattr(lst, _slot_attr())
    setattr(lst, _slot_attr(), new_cat)
    lst.store_info_at = utcnow()
    if lst.item:
        lst.item.tier_since = utcnow()
        add_event(db, lst.item, "store_category",
                  f"Sale tier {category_name(old)} → {category_name(new_cat)} ({how})", lst.ebay_item_id)


def tier_candidates(db: Session) -> list[tuple[Listing, dict]]:
    out = []
    for lst in db.query(Listing).filter(Listing.status == "active").all():
        p = tier_plan(lst)
        if p and not p["top"]:
            out.append((lst, p))
    out.sort(key=lambda x: x[1]["due"] or utcnow())
    return out


def run_tiers(db: Session) -> str:
    if not settings.get("TIER_ENABLED"):
        return "sale tiers disabled"
    if not tier_ids():
        return "no tiers configured"
    acct = account(db)
    if not acct:
        return "eBay not connected"
    refresh_listing_details(db, acct)
    if settings.get("TIER_MODE") == "at_relist":
        due = sum(1 for _, p in tier_candidates(db) if p.get("is_due"))
        return f"{due} listing(s) due — tiers move when end & relist runs"
    dry = settings.get("AUTOMATION_DRY_RUN")
    max_n = int(settings.get("TIER_MAX_PER_RUN") or 100)
    n = err = 0
    for lst, p in tier_candidates(db):
        if n >= max_n:
            break
        if not p.get("is_due"):
            continue
        cur, new = category_name(p["current"]), category_name(p["next"])
        if dry:
            _log(db, "tier", "dry_run", f"Would move “{lst.title}” from {cur} to {new}", lst)
            n += 1
            continue
        try:
            ebay.trading(db, acct, "ReviseFixedPriceItem",
                         f"<Item><ItemID>{lst.ebay_item_id}</ItemID>{storefront_xml(lst, p['next'])}</Item>")
        except ebay.EbayError as exc:
            err += 1
            _log(db, "tier", "error", f"Could not move “{lst.title}” to {new}: {exc}", lst)
            continue
        apply_tier_change(db, lst, p["next"], "revised")
        db.commit()
        _log(db, "tier", "ok", f"Moved “{lst.title}” from {cur} to {new}", lst)
        n += 1
    return f"{n} moved up a tier{' (dry run)' if dry else ''}, {err} errors"


# ================================================================== Best Offer
def best_offer_limits(price: float | None) -> tuple[float | None, float | None]:
    """(auto-accept, auto-decline) prices for a listing price, or None where not set/invalid."""
    if not price:
        return None, None
    acc_pct = float(settings.get("BESTOFFER_AUTO_ACCEPT_PCT") or 0)
    dec_pct = float(settings.get("BESTOFFER_AUTO_DECLINE_PCT") or 0)
    acc = round(price * acc_pct / 100, 2) if 0 < acc_pct < 100 else None
    dec = round(price * dec_pct / 100, 2) if 0 < dec_pct < 100 else None
    if acc is not None and acc >= price:
        acc = None
    if acc is not None and dec is not None and dec >= acc:
        dec = None
    return acc, dec


def best_offer_candidates(db: Session, include_unknown: bool = False) -> list[Listing]:
    days = int(settings.get("BESTOFFER_AFTER_DAYS") or 0)
    cutoff = utcnow() - timedelta(days=days)
    out = []
    for lst in db.query(Listing).filter(Listing.status == "active").all():
        if lst.best_offer or (lst.best_offer is None and not include_unknown):
            continue
        if (lst.listing_type or "FixedPriceItem") != "FixedPriceItem":
            continue
        if lst.item is not None and not lst.item.best_offer_enabled:
            continue
        start = _age_start(lst.item, lst)
        if start and start <= cutoff:
            out.append(lst)
    out.sort(key=lambda l: _age_start(l.item, l) or utcnow())
    return out


def run_best_offer(db: Session) -> str:
    if not settings.get("BESTOFFER_ENABLED"):
        return "Best Offer automation disabled"
    acct = account(db)
    if not acct:
        return "eBay not connected"
    refresh_listing_details(db, acct)
    dry = settings.get("AUTOMATION_DRY_RUN")
    max_n = int(settings.get("BESTOFFER_MAX_PER_RUN") or 100)
    n = err = 0
    for lst in best_offer_candidates(db)[:max_n]:
        acc, dec = best_offer_limits(lst.price)
        limits = ", ".join(x for x in [f"auto-accept ≥ {acc:.2f}" if acc else "", f"auto-decline < {dec:.2f}" if dec else ""] if x)
        if dry:
            _log(db, "best_offer", "dry_run", f"Would turn on Best Offer for “{lst.title}”" + (f" ({limits})" if limits else ""), lst)
            n += 1
            continue
        details = "".join([f"<BestOfferAutoAcceptPrice>{acc:.2f}</BestOfferAutoAcceptPrice>" if acc else "",
                           f"<MinimumBestOfferPrice>{dec:.2f}</MinimumBestOfferPrice>" if dec else ""])
        base = f"<ItemID>{lst.ebay_item_id}</ItemID><BestOfferDetails><BestOfferEnabled>true</BestOfferEnabled></BestOfferDetails>"
        note = ""
        try:
            try:
                ebay.trading(db, acct, "ReviseFixedPriceItem",
                             f"<Item>{base}" + (f"<ListingDetails>{details}</ListingDetails>" if details else "") + "</Item>")
            except ebay.EbayError:
                if not details:
                    raise
                # e.g. listing is in a markdown sale event, or the category doesn't allow automatic responses
                ebay.trading(db, acct, "ReviseFixedPriceItem", f"<Item>{base}</Item>")
                note = " (eBay refused the automatic accept/decline limits, so Best Offer is on without them)"
                limits = ""
        except ebay.EbayError as exc:
            err += 1
            _log(db, "best_offer", "error", f"Could not turn on Best Offer for “{lst.title}”: {exc}", lst)
            continue
        lst.best_offer = True
        if lst.item:
            add_event(db, lst.item, "best_offer", "Best Offer turned on" + (f" — {limits}" if limits else ""), lst.ebay_item_id)
        db.commit()
        _log(db, "best_offer", "ok", f"Turned on Best Offer for “{lst.title}”" + (f" ({limits})" if limits else "") + note, lst)
        n += 1
    return f"{n} listing(s) got Best Offer{' (dry run)' if dry else ''}, {err} errors"
