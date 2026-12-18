"""
app/entitlements.py - who may use IMOWE's AI features, and how much.

Plans (each one lasts a 4-month semester = 120 days):
    trial     7 days free, 10 hours total
    basic     $20, 20 hours of use per month
    standard  $30, 50 hours of use per month
    full      $50, unlimited

"Use" is measured in seconds charged per action (see COST). Reading your own materials is free.
A usage month is a 30-day block counted from the day the plan started.

Nothing is blocked until you set the environment variable BILLING_ENFORCED=true. Before that,
usage is still recorded so you can see real numbers first.
"""
import os
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app import models

SEMESTER_DAYS = 120
TRIAL_DAYS = 7
USAGE_MONTH_DAYS = 30
HOUR = 3600

# Academic Learning semester plans. Ids stay the same in the database; only the names changed.
# ALLOWANCES ARE PLACEHOLDERS: the pricing document says to set them after measuring real cost.
PLANS = {
    "basic":    {"name": "Student Basic",   "price": 20, "hours": 20},
    "standard": {"name": "Student Plus",    "price": 30, "hours": 50},
    "full":     {"name": "Student Premium", "price": 50, "hours": 100},   # largest allowance, never "unlimited"
}

# SkillPath course price depends on level only. It never changes the AI allowance.
COURSE_PRICES = {"beginner": 15, "intermediate": 50, "advanced": 130}
COURSE_LABEL = {"beginner": "Short course", "intermediate": "Intermediate course", "advanced": "Advanced course"}
LEARNER = {"name": "SkillPath learner", "hours": 10}   # same baseline for every course level (placeholder)
COURSE_ACCESS_DAYS = 180                               # placeholder access period after buying a course

# Top-up credit packs. 1 credit = 1 minute of use. Prices are placeholders; they never expire.
CREDIT_SECONDS = 60
PACKS = {
    "credits_100":  {"name": "100 credits",  "credits": 100,  "price": 5},
    "credits_300":  {"name": "300 credits",  "credits": 300,  "price": 12},
    "credits_1000": {"name": "1,000 credits", "credits": 1000, "price": 35},
}
TRIAL = {"name": "Free trial", "hours": 10}

# seconds of "use" charged each time
COST = {
    "tutor": 60, "video": 300, "narration": 30, "narration_material": 120, "explain": 30,
    "summary": 120, "flashcards": 120, "quiz": 120, "chapters": 120,
    "meeting": 0, "meeting_ping": 20,
    "skill_course": 300, "skill_lesson": 120, "skill_ask": 60,
    "proof_create": 300, "proof_submit": 300, "org_assessment": 300, "org_candidate": 300,
}


def enforced() -> bool:
    return (os.getenv("BILLING_ENFORCED") or "").strip().lower() in ("1", "true", "yes", "on")


def get_subscription(db: Session, user_id: str) -> models.Subscription:
    """The student's plan. Everyone gets the free trial the first time we look."""
    sub = db.query(models.Subscription).filter(models.Subscription.user_id == user_id).first()
    if not sub:
        now = datetime.utcnow()
        sub = models.Subscription(
            user_id=user_id, plan="trial", starts_at=now, expires_at=now + timedelta(days=TRIAL_DAYS),
        )
        db.add(sub)
        db.commit()
    return sub


def limit_seconds(sub: models.Subscription) -> int | None:
    if sub.plan == "trial":
        hours = TRIAL["hours"]
    elif sub.plan == "learner":
        hours = LEARNER["hours"]
    else:
        hours = PLANS.get(sub.plan, {}).get("hours")
    return None if hours is None else int(hours * HOUR)


def window_start(sub: models.Subscription, now: datetime) -> datetime:
    if sub.plan == "trial":
        return sub.starts_at
    blocks = max(0, (now - sub.starts_at).days // USAGE_MONTH_DAYS)
    return sub.starts_at + timedelta(days=USAGE_MONTH_DAYS * blocks)


def used_seconds(db: Session, user_id: str, since: datetime) -> int:
    total = (
        db.query(func.coalesce(func.sum(models.UsageEvent.seconds), 0))
        .filter(models.UsageEvent.user_id == user_id, models.UsageEvent.created_at >= since,
                models.UsageEvent.paid.is_(False))
        .scalar()
    )
    return int(total or 0)


def credit_balance(db: Session, user_id: str) -> int:
    """Purchased credits left (whole credits)."""
    g = db.query(func.coalesce(func.sum(models.CreditGrant.credits), 0)).filter(models.CreditGrant.user_id == user_id).scalar() or 0
    u = db.query(func.coalesce(func.sum(models.UsageEvent.seconds), 0)).filter(
        models.UsageEvent.user_id == user_id, models.UsageEvent.paid.is_(True)).scalar() or 0
    return max(0, int(g) - int(-(-int(u) // CREDIT_SECONDS)))


def _allowance_left(db: Session, user_id: str, sub: models.Subscription, now: datetime) -> bool:
    lim = limit_seconds(sub)
    return lim is None or used_seconds(db, user_id, window_start(sub, now)) < lim


def snapshot(db: Session, user_id: str) -> dict:
    sub = get_subscription(db, user_id)
    now = datetime.utcnow()
    active = sub.expires_at > now
    lim = limit_seconds(sub)
    used = used_seconds(db, user_id, window_start(sub, now))
    ws = window_start(sub, now)
    return {
        "plan": sub.plan,
        "plan_name": TRIAL["name"] if sub.plan == "trial" else PLANS.get(sub.plan, {}).get("name", sub.plan),
        "status": ("trial" if sub.plan == "trial" else "active") if active else "expired",
        "expires_at": sub.expires_at,
        "days_left": max(0, (sub.expires_at - now).days + (1 if (sub.expires_at - now).seconds else 0)) if active else 0,
        "used_hours": round(used / HOUR, 1),
        "limit_hours": None if lim is None else round(lim / HOUR, 1),
        "resets_at": None if (lim is None or sub.plan == "trial") else ws + timedelta(days=USAGE_MONTH_DAYS),
        "credits": credit_balance(db, user_id),
        "enforced": enforced(),
        "packs": [{"id": k, **v} for k, v in PACKS.items()],
        "costs": {k: round(v / CREDIT_SECONDS, 1) for k, v in COST.items() if v},
    }


def add_usage(db: Session, user_id: str, seconds: int) -> None:
    if seconds <= 0:
        return
    sub = get_subscription(db, user_id)
    now = datetime.utcnow()
    # Included allowance first; once it is used up, spend purchased credits instead.
    paid = enforced() and not _allowance_left(db, user_id, sub, now) and credit_balance(db, user_id) > 0
    db.add(models.UsageEvent(user_id=user_id, seconds=int(seconds), paid=paid))
    db.commit()


def ensure_allowed(db: Session, user_id: str) -> None:
    """Raises 402 if billing is enforced and this student has no usable plan or hours."""
    sub = get_subscription(db, user_id)
    if not enforced():
        return
    now = datetime.utcnow()
    if sub.expires_at <= now:
        raise HTTPException(status_code=402, detail={
            "code": "subscription_required",
            "msg": "Your free trial has ended. Choose a plan to keep learning." if sub.plan == "trial"
                   else "Your plan has ended. Renew to keep using IMOWE.",
        })
    if not _allowance_left(db, user_id, sub, now) and credit_balance(db, user_id) <= 0:
        raise HTTPException(status_code=402, detail={
            "code": "usage_limit",
            "msg": "You've used your included AI allowance. Wait for it to reset or buy top-up credits. Your work is saved.",
        })


def has_course(db: Session, user_id: str, course_id: str) -> bool:
    return db.query(models.Payment.id).filter(
        models.Payment.user_id == user_id, models.Payment.kind == "course",
        models.Payment.ref == course_id, models.Payment.status == "paid").first() is not None


def gate(kind: str):
    """Use as: dependencies=[Depends(entitlements.gate("tutor"))] on an AI route."""
    cost = COST[kind]

    def dependency(db: Session = Depends(get_db), user: models.User = Depends(get_current_user)):
        ensure_allowed(db, user.id)
        add_usage(db, user.id, cost)

    return dependency
