"""Selector/validator "remember me" tokens.

The cookie carries ``selector.validator``. The selector finds a row; the
validator is compared against a SHA-256 digest. Every successful restore rotates
the validator and remembers the previous digest for a short grace period so two
tabs opening at once do not look like a stolen cookie.
"""

import hashlib
import ipaddress
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import RememberToken

logger = logging.getLogger(__name__)

COOKIE_NAMES = {"site": "remember_me", "admin": "admin_remember_me"}
THEFT = object()


def cookie_name(scope):
    return COOKIE_NAMES.get(scope, COOKIE_NAMES["site"])


def scope_for_request(request):
    return "admin" if request.path.startswith("/admin") else "site"


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    raw = forwarded.split(",")[0].strip() or request.META.get("REMOTE_ADDR", "")
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


def issue(user, request, scope):
    """Create a token row and return the raw cookie value. Never stores the raw value."""
    now = timezone.now()
    RememberToken.objects.filter(expires_at__lte=now).delete()
    existing = user.remember_tokens.filter(scope=scope).order_by("last_used_at")
    overflow = existing.count() - 9
    if overflow > 0:
        RememberToken.objects.filter(pk__in=list(existing.values_list("pk", flat=True)[:overflow])).delete()
    selector = secrets.token_hex(8)
    validator = secrets.token_urlsafe(32)
    RememberToken.objects.create(
        selector=selector,
        validator_hash=_digest(validator),
        user=user,
        scope=scope,
        session_key=request.session.session_key or "",
        user_agent=request.META.get("HTTP_USER_AGENT", "")[:255],
        ip_address=_client_ip(request),
        last_used_at=now,
        expires_at=now + timedelta(days=settings.SESSION_REMEMBER_DAYS),
    )
    return f"{selector}.{validator}"


def consume(raw, scope, request):
    """Validate a cookie.

    Returns ``(user, new_cookie_value, token)`` where ``new_cookie_value`` is a
    rotated value (``None`` when replaying within the rotation grace window),
    ``THEFT`` when a valid selector came with a wrong validator, or ``None``
    when the cookie is unknown/expired.
    """
    if not raw or "." not in raw:
        return None
    selector, _, validator = raw.partition(".")
    token = RememberToken.objects.select_related("user").filter(selector=selector, scope=scope).first()
    if token is None:
        return None
    now = timezone.now()
    if token.expires_at <= now:
        token.delete()
        return None
    if not token.user.is_active:
        RememberToken.objects.filter(user=token.user).delete()
        return None

    digest = _digest(validator)
    if secrets.compare_digest(token.validator_hash, digest):
        new_validator = secrets.token_urlsafe(32)
        token.previous_hash = token.validator_hash
        token.validator_hash = _digest(new_validator)
        token.last_used_at = now
        token.save(update_fields=["previous_hash", "validator_hash", "last_used_at"])
        return token.user, f"{selector}.{new_validator}", token

    grace = timedelta(seconds=getattr(settings, "REMEMBER_TOKEN_GRACE_SECONDS", 120))
    if (
        token.previous_hash
        and secrets.compare_digest(token.previous_hash, digest)
        and now - token.last_used_at <= grace
    ):
        return token.user, None, token

    RememberToken.objects.filter(user=token.user).delete()
    logger.warning("Remember-me token reuse detected for user id=%s scope=%s", token.user_id, scope)
    return THEFT


def revoke_cookie(raw, scope):
    if not raw or "." not in raw:
        return
    RememberToken.objects.filter(selector=raw.partition(".")[0], scope=scope).delete()


def revoke_all(user):
    RememberToken.objects.filter(user=user).delete()


def revoke_session(session_key):
    if session_key:
        RememberToken.objects.filter(session_key=session_key).delete()


def set_cookie(response, scope, value):
    response.set_cookie(
        cookie_name(scope),
        value,
        max_age=settings.SESSION_REMEMBER_DAYS * 86400,
        httponly=True,
        secure=settings.SESSION_COOKIE_SECURE,
        samesite="Lax",
        path=settings.SESSION_COOKIE_PATH,
        domain=settings.SESSION_COOKIE_DOMAIN,
    )


def delete_cookie(response, scope):
    response.delete_cookie(
        cookie_name(scope),
        path=settings.SESSION_COOKIE_PATH,
        domain=settings.SESSION_COOKIE_DOMAIN,
        samesite="Lax",
    )
