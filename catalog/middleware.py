import logging
import time
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import login as auth_login, logout
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.middleware import SessionMiddleware
from django.contrib.sessions.models import Session
from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.http import http_date

from . import remember
from .models import RememberToken, UserDevice

ADMIN_SESSION_COOKIE = "admin_sessionid"

# These endpoints must keep working even when the current session has timed out:
# they are how a visitor signs in again (or resets a forgotten password), and a
# remembered browser must be able to show the login form instead of silently
# restoring a low-trust session.
SESSION_EXEMPT_PATHS = {
    "/api/auth/login/",
    "/api/auth/signup/",
    "/api/auth/logout/",
    "/api/auth/google/",
    "/api/auth/google/callback/",
    "/api/auth/password-reset/",
    "/api/auth/password-reset-confirm/",
    "/admin/login/",
    "/admin/logout/",
    "/admin/password_reset/",
    "/admin/password_reset/done/",
}

REMEMBER_EXEMPT_PATHS = SESSION_EXEMPT_PATHS | {
    "/api/auth/signup/",
    "/api/auth/email-check/",
    "/api/auth/verify-code/",
    "/api/auth/verify-email/",
    "/api/auth/verify-email/resend/",
    "/login.html",
    "/signup.html",
    "/verify-email.html",
    "/forgot-password.html",
    "/reset-password.html",
}

# The reset link carries its uid/token in the path, so match the prefix.
REMEMBER_EXEMPT_PREFIXES = ("/admin/reset/",)


def remember_exempt(path):
    return path in REMEMBER_EXEMPT_PATHS or path.startswith(REMEMBER_EXEMPT_PREFIXES)

logger = logging.getLogger(__name__)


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


class RememberMeMiddleware:
    """Restore a short session from the rotating remember cookie.

    The site and /admin/ each have their own remember cookie, so logging out of
    one never silently signs the other back in. A restored session is marked
    ``fena_auth_level = "remember"``: sensitive endpoints ask for the password
    again and unsafe admin requests are sent back to the admin login form.
    """

    SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
    SKIP_PREFIXES = ("/static/", "/media/", "/favicon")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        scope = remember.scope_for_request(request)
        request.remember_scope = scope
        self.restore(request, scope)

        if self.admin_needs_password(request, scope):
            request.fena_keep_remember = True
            logout(request)
            target = "/admin/login/?reauth=1&next=" + quote(request.get_full_path(), safe="")
            response = redirect(target)
            return self.attach_cookie(request, response, scope)

        response = self.get_response(request)
        return self.attach_cookie(request, response, scope)

    def restore(self, request, scope):
        if request.method not in self.SAFE_METHODS:
            return
        if request.user.is_authenticated or request.path.startswith(self.SKIP_PREFIXES):
            return
        if remember_exempt(request.path):
            return
        raw = request.COOKIES.get(remember.cookie_name(scope))
        if not raw:
            return
        result = remember.consume(raw, scope, request)
        if result is remember.THEFT:
            request.fena_drop_remember = True
            return
        if result is None:
            request.fena_drop_remember = True
            return
        user, new_value, token = result
        if scope == "admin" and not user.is_staff:
            return

        request.fena_auto_login = True
        auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        session = request.session
        now = timezone.now().timestamp()
        session["fena_remember"] = True
        session["fena_auth_level"] = "remember"
        session["fena_password_at"] = None
        session["fena_login_at"] = now
        session["fena_last_seen"] = now
        if token.session_key != session.session_key:
            token.session_key = session.session_key or ""
            token.save(update_fields=["session_key"])
        if new_value:
            request.fena_rotated_remember = (scope, new_value)

    def admin_needs_password(self, request, scope):
        if scope != "admin" or request.method in self.SAFE_METHODS:
            return False
        if remember_exempt(request.path):
            return False
        return getattr(request.user, "is_authenticated", False) and request.session.get(
            "fena_auth_level"
        ) == "remember"

    def attach_cookie(self, request, response, scope):
        if getattr(request, "fena_clear_remember", False):
            remember.revoke_cookie(request.COOKIES.get(remember.cookie_name(scope)), scope)
            remember.delete_cookie(response, scope)
            return response
        if getattr(request, "fena_issue_remember", False) and request.user.is_authenticated:
            value = remember.issue(request.user, request, getattr(request, "fena_issue_scope", scope))
            remember.set_cookie(response, getattr(request, "fena_issue_scope", scope), value)
            return response
        rotated = getattr(request, "fena_rotated_remember", None)
        if rotated:
            remember.set_cookie(response, rotated[0], rotated[1])
        elif getattr(request, "fena_drop_remember", False):
            remember.delete_cookie(response, scope)
        return response


class SessionIdleTimeoutMiddleware:
    """End sign-ins that have been idle for too long.

    Every session is a browser-session cookie capped at 12 hours and ended after
    30 minutes without a request (the player sends a heartbeat while watching).
    A remembered browser gets a fresh low-trust session from its rotating cookie
    on the next navigation instead of keeping this one alive. Staff sessions in
    /admin/ expire after 15 minutes of inactivity.

    While the player is actually playing it renews a short watch lease, and the
    idle clock is paused for as long as that lease is fresh. Pausing the film
    ends the lease so the normal idle clock resumes.

    The idle clock is stored in the session and refreshed at most once a minute,
    so ordinary browsing does not write to the database on every API call.
    """

    TOUCH_SECONDS = 60

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        session = getattr(request, "session", None)
        if (
            not user
            or not user.is_authenticated
            or session is None
            or request.path in SESSION_EXEMPT_PATHS
            or request.path.startswith(("/static/", "/media/"))
        ):
            return self.get_response(request)

        is_admin = (
            getattr(request, "session_cookie_name", "") == ADMIN_SESSION_COOKIE
            or request.path.startswith("/admin")
        )
        now = time.time()
        login_at = self._number(session.get("fena_login_at")) or now
        if "fena_login_at" not in session:
            session["fena_login_at"] = login_at
        last_seen = self._number(session.get("fena_last_seen")) or now
        watch_until = self._number(session.get("fena_watching_until")) or 0
        watching = now < watch_until
        if "fena_watching_until" in session and not watching:
            session.pop("fena_watching_until", None)

        expired = now - login_at > settings.SESSION_ABSOLUTE_HOURS * 3600
        idle_minutes = settings.ADMIN_SESSION_IDLE_MINUTES if is_admin else settings.SESSION_IDLE_MINUTES
        if not watching:
            expired = expired or now - last_seen > idle_minutes * 60

        if expired:
            # An idle timeout ends this short session but keeps the remember
            # credential so the next visit can start a fresh low-trust one.
            request.fena_keep_remember = True
            logout(request)
            if request.path.startswith("/api/"):
                response = JsonResponse(
                    {
                        "error": "Your session ended after a period without activity. Sign in to continue.",
                        "expired": True,
                    },
                    status=401,
                )
                add_never_cache_headers(response)
                return response
            target = "/admin/login/" if is_admin else "/login.html"
            return redirect(f"{target}?expired=1&next={quote(request.get_full_path(), safe='')}")

        if now - last_seen > self.TOUCH_SECONDS:
            session["fena_last_seen"] = now
        return self.get_response(request)

    @staticmethod
    def _number(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None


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
        RememberToken.objects.filter(session_key=device.session_key).delete()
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
