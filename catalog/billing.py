from datetime import timedelta
from math import ceil

from django.conf import settings
from django.utils import timezone

from .models import Payment, Subscription


def start_trial(user):
    """One free trial per account, granted once the email is verified. Never re-granted after it lapses."""
    days = settings.TRIAL_DAYS
    if days <= 0 or user.subscriptions.exists():
        return None
    now = timezone.now()
    return Subscription.objects.create(
        user=user,
        status=Subscription.Status.TRIALING,
        started_at=now,
        expires_at=now + timedelta(days=days),
    )


def current_subscription(user):
    if not user.is_authenticated:
        return None
    return user.subscriptions.filter(expires_at__gt=timezone.now()).first()


def is_admin_account(user):
    """Backoffice accounts never expire; they run the site, they don't buy access."""
    return user.is_authenticated and user.is_staff


def has_access(user):
    return is_admin_account(user) or current_subscription(user) is not None


def download_allowance(user, sub=None):
    """Downloads follow the current term's plan; no plan means no download rights."""
    if sub is None:
        sub = current_subscription(user)
    plan = sub.plan if sub else None
    enabled = bool(plan and plan.downloads_enabled)
    limit = plan.download_limit if plan else 0
    used = sub.downloads.count() if enabled else 0
    remaining = max(0, limit - used) if enabled and limit else None
    return {
        "enabled": enabled,
        "limit": limit,
        "used": used,
        "remaining": remaining,
        "allowed": enabled and (limit == 0 or used < limit),
    }


def apply_status(payment, payload):
    """Sync a Payment from a Pesapal transaction-status response and grant access when paid."""
    try:
        code = int(payload.get("payment_status_code"))
    except (TypeError, ValueError):
        return payment
    payment.status = Payment.STATUS_BY_CODE.get(code, Payment.Status.PENDING)
    payment.raw = payload
    payment.save(update_fields=["status", "raw", "updated_at"])
    if payment.status == Payment.Status.COMPLETE:
        payment.grant_access()
    return payment


def access_payload(user):
    if is_admin_account(user):
        return {
            "access": True,
            "status": "staff",
            "plan": "Admin access",
            "expires_at": None,
            "days_left": None,
            "unlimited": True,
            "downloads": {"enabled": False, "limit": 0, "used": 0, "remaining": None, "allowed": False},
        }
    sub = current_subscription(user)
    if sub is None:
        return {
            "access": False,
            "status": "none",
            "plan": None,
            "expires_at": None,
            "days_left": 0,
            "downloads": {"enabled": False, "limit": 0, "used": 0, "remaining": None, "allowed": False},
        }
    if sub.plan:
        plan_name = sub.plan.name
    elif sub.status == Subscription.Status.TRIALING:
        plan_name = "Free trial"
    elif sub.status == Subscription.Status.ACTIVE:
        plan_name = "Free month"
    else:
        plan_name = None
    return {
        "access": True,
        "status": sub.status,
        "plan": plan_name,
        "expires_at": sub.expires_at.isoformat(),
        # Rounded up so a fresh 7-day trial reads "7 days left", not 6.
        "days_left": max(0, ceil((sub.expires_at - timezone.now()).total_seconds() / 86400)),
        "downloads": download_allowance(user, sub),
    }
