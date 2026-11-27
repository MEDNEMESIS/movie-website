import logging

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from legal import services as legal_services

logger = logging.getLogger(__name__)

PAGES = {
    "index",
    "landing",
    "movies",
    "series",
    "popular",
    "trends",
    "plans",
    "payment-return",
    "about",
    "contact",
    "details",
    "watch",
    "search",
    "watchlist",
    "profile",
    "vjs",
    "vj",
    "become-a-vj",
    "login",
    "signup",
    "verify-email",
    "forgot-password",
    "reset-password",
}

# Reachable without an account. The two password-reset pages must stay public so a
# logged-out user can recover access; login/signup are the entry points. The
# marketing pages are public so a visitor can see what the service is before
# signing up, and the landing page replaces the catalog on the home URL.
PUBLIC_PAGES = {
    "login",
    "signup",
    "verify-email",
    "forgot-password",
    "reset-password",
    "landing",
    "about",
    "contact",
    "plans",
}


@never_cache
def not_found(request, exception=None):
    logger.warning("404 Not Found: %s %r", request.method, request.path)
    if request.path == "/api" or request.path.startswith("/api/"):
        return JsonResponse(
            {"error": "Not found.", "code": "not_found"},
            status=404,
        )
    return render(request, "404.html", status=404)


@ensure_csrf_cookie
def serve_frontend(request, page="index.html"):
    name = page[:-5] if page.endswith(".html") else page
    if name not in PAGES:
        raise Http404()
    authed = request.user.is_authenticated
    registration_documents = legal_services.registration_documents()
    checkout_documents = legal_services.checkout_documents()
    context = {
        "google_enabled": bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET),
        "otp_minutes": settings.EMAIL_OTP_MINUTES,
        "otp_resend_seconds": settings.EMAIL_OTP_RESEND_SECONDS,
        "legal_registration": registration_documents,
        "legal_checkout": checkout_documents,
        "legal_registration_data": [
            legal_services.document_payload(document) for document in registration_documents
        ],
        "legal_checkout_data": [
            legal_services.document_payload(document) for document in checkout_documents
        ],
        "legal_pending": legal_services.pending_documents(request.user, "registration") if authed else [],
    }
    if name == "index" and not authed:
        return render(request, "landing.html", context)
    if name == "landing" and authed:
        return redirect("/index.html")
    if name not in PUBLIC_PAGES and not authed:
        return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
    return render(request, f"{name}.html", context)
