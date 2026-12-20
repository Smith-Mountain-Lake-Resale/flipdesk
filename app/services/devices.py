"""Paired apps: bearer tokens and one-time pairing codes."""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from .. import config
from ..models import ApiDevice, PairingCode, User
from ..util import utcnow
from .authn import Throttle, client_ip

PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
PAIR_TTL = timedelta(minutes=10)
pair_throttle = Throttle(limit=20, window=15 * 60)   # per IP, wrong pairing codes
token_throttle = Throttle(limit=60, window=5 * 60)   # per IP, unknown bearer tokens


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _norm_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch in PAIR_ALPHABET)


def new_pairing_code(db: Session, user: User | None) -> tuple[str, int]:
    """Create a one-time code (shown as XXXX-XXXX). Returns (code, seconds valid)."""
    db.query(PairingCode).filter(PairingCode.expires_at < utcnow()).delete()
    raw = "".join(secrets.choice(PAIR_ALPHABET) for _ in range(8))
    db.add(PairingCode(user_id=user.id if user else None, code_hash=_h(raw), expires_at=utcnow() + PAIR_TTL))
    db.commit()
    return f"{raw[:4]}-{raw[4:]}", int(PAIR_TTL.total_seconds())


def redeem_pairing_code(db: Session, request: Request, code: str) -> PairingCode:
    ip = client_ip(request)
    wait = pair_throttle.blocked(ip)
    if wait:
        raise HTTPException(429, f"Too many attempts. Try again in {wait // 60 + 1} min.")
    pc = db.query(PairingCode).filter_by(code_hash=_h(_norm_code(code))).first()
    if pc is None or pc.used or pc.expires_at < utcnow():
        pair_throttle.fail(ip)
        raise HTTPException(400, "That pairing code is wrong or has expired. Create a new one on the Account page.")
    pc.used = True
    return pc


def issue_token(db: Session, user: User | None, name: str, platform: str | None, app_version: str | None,
                request: Request) -> tuple[str, ApiDevice]:
    token = "fdk_" + secrets.token_urlsafe(32)
    dev = ApiDevice(user_id=user.id if user else None, name=(name or "Device").strip()[:120] or "Device",
                    platform=(platform or "")[:40] or None, app_version=(app_version or "")[:40] or None,
                    token_hash=_h(token), epoch=(user.session_epoch or 0) if user else 0,
                    last_seen=utcnow(), last_ip=client_ip(request))
    db.add(dev)
    db.commit()
    return token, dev


def authenticate(db: Session, request: Request) -> tuple[ApiDevice | None, User | None]:
    """Resolve the bearer token. Raises 401 if missing/invalid/revoked."""
    auth = request.headers.get("authorization") or ""
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if config.AUTH_MODE == "none" and not token:
        return None, None
    ip = client_ip(request)
    if not token:
        raise HTTPException(401, "Sign in required")
    wait = token_throttle.blocked(ip)
    if wait:
        raise HTTPException(429, "Too many failed attempts")
    dev = db.query(ApiDevice).filter_by(token_hash=_h(token)).first()
    if dev is None or dev.revoked:
        token_throttle.fail(ip)
        raise HTTPException(401, "This device was disconnected. Pair it again.")
    user = db.get(User, dev.user_id) if dev.user_id else None
    if config.AUTH_MODE != "none":
        if user is None or user.is_active is False or (user.session_epoch or 0) != (dev.epoch or 0):
            raise HTTPException(401, "This device was signed out. Pair it again.")
    now = utcnow()
    if dev.last_seen is None or (now - dev.last_seen).total_seconds() > 60 or dev.last_ip != ip:
        dev.last_seen, dev.last_ip = now, ip
        db.commit()
    return dev, user


def list_for(db: Session, user: User | None) -> list[ApiDevice]:
    q = db.query(ApiDevice).filter(ApiDevice.revoked.is_(False))
    if user is not None:
        q = q.filter(ApiDevice.user_id == user.id)
    return q.order_by(ApiDevice.last_seen.desc()).all()
