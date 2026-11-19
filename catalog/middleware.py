import logging
from datetime import timedelta

from django.db import DatabaseError
from django.utils import timezone

from .models import UserDevice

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
