import logging
import time
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.middleware import SessionMiddleware
from django.contrib.sessions.models import Session
from django.db import DatabaseError
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date

from .models import UserDevice

ADMIN_SESSION_COOKIE = "admin_sessionid"

logger = logging.getLogger(__name__)


def requires_reauthentication(session):
    if not session.get("fena_remember"):
        return False
    password_at = session.get("fena_password_at")
    return not isinstance(password_at, (int, float)) or time.time() - password_at >= settings.SESSION_COOKIE_AGE


def describe_device(user_agent):
    ua = (user_agent or "").lower()
    if "iphone" in ua or "ipod" in ua:
        kind, device = "mobile", "iPhone"
    elif "ipad" in ua:
        kind, device = "tablet", "iPad"
    elif "android" in ua:
        kind = "tablet" if "tablet" in ua else "mobile"
        device = "Android tablet" if kind == "tablet" else "Android phone"
    elif "windows" in ua:
        kind, device = "desktop", "Windows PC"
    elif "macintosh" in ua or "mac os" in ua:
        kind, device = "desktop", "Mac"
    elif "linux" in ua:
        kind, device = "desktop", "Linux computer"
    else:
        kind, device = "desktop", "Unknown device"

    if "edg/" in ua or "edget" in ua:
        browser = "Edge"
    elif "chrome" in ua or "crios" in ua:
        browser = "Chrome"
    elif "firefox" in ua or "fxios" in ua:
        browser = "Firefox"
    elif "safari" in ua:
        browser = "Safari"
    else:
        browser = ""
    return (f"{browser} on {device}" if browser else device)[:80], kind


class SplitAdminSessionMiddleware(SessionMiddleware):
    """Give /admin/ its own session cookie.

    Django stores one login per session, so signing out of the site would also
    sign staff out of the admin. A separate cookie keeps the two independent.
    """

    def _cookie_name(self, request):
        return ADMIN_SESSION_COOKIE if request.path.startswith("/admin") else settings.SESSION_COOKIE_NAME

    def process_request(self, request):
        request.session_cookie_name = self._cookie_name(request)
        request.session = self.SessionStore(request.COOKIES.get(request.session_cookie_name))

    def process_response(self, request, response):
        name = getattr(request, "session_cookie_name", settings.SESSION_COOKIE_NAME)
        try:
            accessed = request.session.accessed
            modified = request.session.modified
            empty = request.session.is_empty()
        except AttributeError:
            return response
        if name in request.COOKIES and empty:
            response.delete_cookie(
                name,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            need_vary_cookie = True
        else:
            need_vary_cookie = accessed
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                if request.session.get_expire_at_browser_close():
                    max_age = None
                    expires = None
                else:
                    max_age = request.session.get_expiry_age()
                    expires = http_date(time.time() + max_age)
                if response.status_code < 500:
                    try:
                        request.session.save()
                    except UpdateError:
                        raise SessionInterrupted(
                            "The request's session was deleted before the request completed."
                        )
                    response.set_cookie(
                        name,
                        request.session.session_key,
                        max_age=max_age,
                        expires=expires,
                        domain=settings.SESSION_COOKIE_DOMAIN,
                        path=settings.SESSION_COOKIE_PATH,
                        secure=settings.SESSION_COOKIE_SECURE or None,
                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )
                    need_vary_cookie = True
        if need_vary_cookie:
            patch_vary_headers(response, ("Cookie",))
        return response


class AdminReauthenticationMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.path.startswith("/admin/")
            and request.method not in {"GET", "HEAD", "OPTIONS", "TRACE"}
            and request.path not in {
                "/admin/login/", "/admin/logout/", "/admin/password_reset/",
                "/admin/password_reset/done/",
            }
            and not request.path.startswith("/admin/reset/")
            and request.user.is_authenticated
            and requires_reauthentication(request.session)
        ):
            target = quote(request.get_full_path(), safe="")
            logout(request)
            request.session["admin_reauth_remember"] = True
            return redirect(f"/admin/login/?reauth=1&next={target}")
        return self.get_response(request)


def enforce_device_limit(user, current_key):
    """Keep an account inside its signed-in device allowance.

    Sessions above the limit are ended oldest-first, so signing in on one more
    device quietly signs out the device that has gone unused the longest.
    The device making the current request is never the one revoked.
    """
    limit = getattr(settings, "MAX_SIGNED_IN_DEVICES", 5)
    if limit <= 0:
        return []
    valid_keys = Session.objects.filter(expire_date__gt=timezone.now()).values_list("session_key", flat=True)
    devices = list(user.devices.filter(session_key__in=valid_keys).order_by("last_seen"))
    overflow = len(devices) - limit
    revoked = []
    for device in devices:
        if overflow <= 0:
            break
        if device.session_key == current_key:
            continue
        Session.objects.filter(session_key=device.session_key).delete()
        device.delete()
        revoked.append(device.name or "Unknown device")
        overflow -= 1
    return revoked


class DeviceSessionMiddleware:
    """Remember which browsers and phones an account is signed in on."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            self.record(request)
        except DatabaseError:
            # Device tracking is bookkeeping; never fail the page for it.
            logger.warning("Could not record device session", exc_info=True)
        return response

    def record(self, request):
        user = getattr(request, "user", None)
        session = getattr(request, "session", None)
        if not user or not user.is_authenticated or session is None or not session.session_key:
            return

        now = timezone.now()
        user_agent = request.META.get("HTTP_USER_AGENT", "")[:255]
        name, kind = describe_device(user_agent)
        device, created = UserDevice.objects.get_or_create(
            session_key=session.session_key,
            defaults={
                "user": user,
                "name": name,
                "kind": kind,
                "user_agent": user_agent,
                "ip_address": request.META.get("REMOTE_ADDR") or None,
                "last_seen": now,
            },
        )
        if not created:
            fields = []
            if device.user_id != user.pk:
                device.user = user
                fields.append("user")
            if now - device.last_seen > timedelta(minutes=5):
                device.last_seen = now
                fields.append("last_seen")
            if device.name != name:
                device.name = name
                fields.append("name")
            if device.kind != kind:
                device.kind = kind
                fields.append("kind")
            if fields:
                device.save(update_fields=fields)

        UserDevice.objects.filter(user=user, last_seen__lt=now - timedelta(days=90)).delete()

        # A fresh session is a new device; trim the account back to its limit.
        if created:
            enforce_device_limit(user, session.session_key)
