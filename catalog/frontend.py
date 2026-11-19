from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie

PAGES = {
    "index",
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
    "forgot-password",
    "reset-password",
}

# Reachable without an account. The two password-reset pages must stay public so a
# logged-out user can recover access; login/signup are the entry points.
PUBLIC_PAGES = {"login", "signup", "forgot-password", "reset-password"}


@ensure_csrf_cookie
def serve_frontend(request, page="index.html"):
    name = page[:-5] if page.endswith(".html") else page
    if name not in PAGES:
        raise Http404()
    if name not in PUBLIC_PAGES and not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
    return render(request, f"{name}.html")
