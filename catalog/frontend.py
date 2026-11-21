from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.csrf import ensure_csrf_cookie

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


@ensure_csrf_cookie
def serve_frontend(request, page="index.html"):
    name = page[:-5] if page.endswith(".html") else page
    if name not in PAGES:
        raise Http404()
    authed = request.user.is_authenticated
    context = {
        "google_enabled": bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET),
        "otp_minutes": settings.EMAIL_OTP_MINUTES,
        "otp_resend_seconds": settings.EMAIL_OTP_RESEND_SECONDS,
    }
    if name == "index" and not authed:
        return render(request, "landing.html", context)
    if name == "landing" and authed:
        return redirect("/index.html")
    if name not in PUBLIC_PAGES and not authed:
        return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
    return render(request, f"{name}.html", context)
