import hashlib
import json
import logging
import os
import secrets
import uuid
from datetime import timedelta
from functools import wraps
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.paginator import Paginator, EmptyPage
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import URLValidator, validate_email
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.encoding import force_bytes, force_str
from django.utils.http import url_has_allowed_host_and_scheme, urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.cache import cache_page, never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.views.decorators.vary import vary_on_cookie, vary_on_headers

from legal import services as legal_services
from legal.services import LegalConsentError

from . import billing, bunny, login_security, pesapal
from .email_validation import EmailValidationError, validate_signup_email
from .forms import ProfilePictureUploadForm
from .middleware import enforce_device_limit, requires_reauthentication
from .models import (
    AccountProfile,
    EmailVerification,
    Episode,
    Movie,
    MovieDownload,
    Payment,
    Plan,
    Referral,
    ReferralProfile,
    ReleaseNotificationState,
    SignupChallenge,
    Subscription,
    UserDevice,
    VJ,
    WatchlistItem,
)

logger = logging.getLogger(__name__)


def _json_error(message, status=400):
    return JsonResponse({"error": message}, status=status)


def _paywall():
    return JsonResponse(
        {"error": "Your Fena Tulabe access has ended. Pick a plan to keep watching.", "paywall": True},
        status=403,
    )


def _reauth_denied():
    return JsonResponse(
        {"error": "Confirm your password to continue.", "reauth": True},
        status=403,
    )


def reauth_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if requires_reauthentication(request.session):
            return _reauth_denied()
        return view(request, *args, **kwargs)

    return wrapper


def _client_ip(request):
    remote = (request.META.get("REMOTE_ADDR") or "").strip()
    if remote in settings.TRUSTED_PROXY_IPS:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded.strip():
            return forwarded.split(",")[0].strip() or remote
    return remote or "unknown"


def _throttled(scope, key, limit, window_seconds):
    """Best-effort cache throttle; keeps one account/network from hammering an endpoint."""
    digest = hashlib.sha256(str(key).encode()).hexdigest()[:24]
    cache_key = f"fena:rate:{scope}:{digest}"
    now = timezone.now().timestamp()
    stamps = [stamp for stamp in cache.get(cache_key, []) if now - stamp < window_seconds]
    if len(stamps) >= limit:
        return True
    stamps.append(now)
    cache.set(cache_key, stamps, window_seconds)
    return False


def _apply_referral(user, code):
    """Attach an invite referral once the invitee has proven the address is real."""
    if not isinstance(code, str) or not code or len(code) > 16 or Referral.objects.filter(invitee=user).exists():
        return
    profile = ReferralProfile.objects.filter(code=code.upper()).first()
    if profile is None or profile.user_id == user.pk:
        return
    if ReferralProfile.invites_remaining(profile.user) > 0:
        Referral.objects.create(inviter=profile.user, invitee=user)


def _verify_account(user):
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user.pk)
        verification = EmailVerification.objects.select_for_update().filter(user=user).first()
        if verification is None or verification.verified_at is not None:
            return user
        if not user.is_active:
            user.is_active = True
            user.save(update_fields=["is_active"])
        verification.verified_at = timezone.now()
        verification.save(update_fields=["verified_at"])
        billing.start_trial(user)
        _apply_referral(user, verification.referral_code)
    return user


def _signup_email_key(email):
    return salted_hmac("catalog.signup-challenge", email, algorithm="sha256").hexdigest()


def _issue_verification(email, challenge):
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = timezone.now()
    minutes = max(1, settings.EMAIL_OTP_MINUTES)
    code_hash = make_password(code)
    send_mail(
        subject="Your Fena Tulabe verification code",
        message=(
            f"Your Fena Tulabe verification code is: {code}\n\n"
            f"Enter it on the signup page within {minutes} minutes. "
            "If you didn't sign up, ignore this email — no account has been created."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
    )
    challenge.code_hash = code_hash
    challenge.sent_at = now
    if challenge.expires_at <= now:
        challenge.expires_at = now + timedelta(minutes=minutes)
    challenge.save()


def _send_signup_code(email, *, create):
    now = timezone.now()
    key = _signup_email_key(email)
    with transaction.atomic():
        if create:
            challenge, created = SignupChallenge.objects.get_or_create(
                email_key=key,
                defaults={
                    "code_hash": "",
                    "sent_at": now - timedelta(seconds=settings.EMAIL_OTP_RESEND_SECONDS),
                    "expires_at": now + timedelta(minutes=max(1, settings.EMAIL_OTP_MINUTES)),
                },
            )
        else:
            challenge = SignupChallenge.objects.filter(email_key=key).first()
            created = False
            if challenge is None:
                return
        challenge = SignupChallenge.objects.select_for_update().get(pk=challenge.pk)
        now = timezone.now()
        if challenge.expires_at <= now:
            if not create:
                challenge.delete()
                return
            challenge.attempts = 0
            challenge.resend_count = 0
            created = True
        if challenge.attempts >= settings.EMAIL_OTP_MAX_ATTEMPTS:
            return
        if not created:
            if (now - challenge.sent_at).total_seconds() < settings.EMAIL_OTP_RESEND_SECONDS:
                return
            if challenge.resend_count >= 5:
                return
            challenge.resend_count += 1
        _issue_verification(email, challenge)


def _strip_stream(payload, request, access=None):
    """Hide the player URLs from anyone without active access; keep the catalogue browsable."""
    if access is None:
        access = billing.has_access(request.user)
    if access:
        payload["locked"] = False
    else:
        payload["locked"] = True
        payload["embed_url"] = None
        payload["hls_url"] = None
    return payload


def _download_payload(user, movie, allowance=None):
    """Plan-level download rights plus whether Bunny has an MP4 for this title."""
    allowance = allowance or billing.download_allowance(user)
    allowance["available"] = bool(movie.download_url)
    allowance["allowed"] = bool(allowance["allowed"] and allowance["available"])
    return allowance


@cache_page(60 * 10)
@vary_on_cookie
@vary_on_headers("Accept-Language")
@login_required
@require_GET
def movie_list(request):
    movies = (
        Movie.objects.filter(is_published=True)
        .select_related("vj")
        .only(
            "slug", "title", "year", "rating", "runtime", "age", "kind",
            "genres", "description", "poster", "backdrop", "featured",
            "tag_new", "tag_popular", "tag_trends", "is_published",
            "vj_id", "vj__name", "vj__slug", "vj__photo", "vj__status",
            "bunny_video_id", "bunny_library_id", "stream_status", "encode_progress",
        )
    )
    tag = request.GET.get("tag")
    kind = request.GET.get("type")
    vj_slug = (request.GET.get("vj") or "").strip()
    query = (request.GET.get("q") or "").strip().lower()[:100]

    if kind in {Movie.Kind.MOVIE, Movie.Kind.SERIES}:
        movies = movies.filter(kind=kind)
    if vj_slug:
        movies = movies.filter(vj__slug=vj_slug, vj__status=VJ.Status.APPROVED)
    if tag == "new":
        movies = movies.filter(tag_new=True)
    elif tag == "popular":
        movies = movies.filter(tag_popular=True)
    elif tag == "trends":
        movies = movies.filter(tag_trends=True)
    if query:
        movies = movies.filter(
            Q(title__icontains=query)
            | Q(description__icontains=query)
            | Q(genres__icontains=query)
        )

    access = billing.has_access(request.user)
    paginator = Paginator(movies, 24)
    page_number = request.GET.get("page", 1)

    try:
        page = paginator.page(page_number)
    except EmptyPage:
        return JsonResponse(
            {
                "results": [],
                "page": 1,
                "pages": 0,
                "total": 0,
                "has_next": False,
                "has_prev": False,
            },
            safe=False,
        )

    payload = [
        _strip_stream(movie.to_api(include_cast=False), request, access)
        for movie in page.object_list
    ]

    return JsonResponse(
        {
            "results": payload,
            "page": page.number,
            "pages": paginator.num_pages,
            "total": paginator.count,
            "has_next": page.has_next(),
            "has_prev": page.has_previous(),
        },
        safe=False,
    )


@cache_page(60 * 10)
@vary_on_cookie
@vary_on_headers("Accept-Language")
@require_GET
def movie_detail(request, slug):
    if not billing.has_access(request.user):
        return _paywall()
    try:
        movie = (
            Movie.objects.select_related("vj")
            .prefetch_related("cast")
            .get(slug=slug, is_published=True)
        )
    except Movie.DoesNotExist:
        return _json_error("Title not found.", 404)
    if movie.bunny_video_id and not movie.stream_ready:
        try:
            bunny.refresh_movie(movie)
            movie.refresh_from_db()
        except bunny.BunnyError:
            pass
    payload = movie.to_api()
    payload["download"] = _download_payload(request.user, movie)
    if movie.kind == Movie.Kind.SERIES:
        payload["episodes"] = [episode.to_api() for episode in movie.episodes.all()]
    return JsonResponse(payload)


@login_required
@require_POST
def movie_download(request, slug):
    """Count a plan-limited download and hand back Bunny's MP4 URL only when allowed."""
    if not billing.has_access(request.user):
        return _paywall()
    movie = get_object_or_404(Movie, slug=slug, is_published=True)
    sub = billing.current_subscription(request.user)
    plan = sub.plan if sub else None
    if not (plan and plan.downloads_enabled):
        return _json_error("Downloads are not available on your plan.", 403)
    if not movie.download_url:
        return _json_error("This title does not have a download ready yet.", 409)

    with transaction.atomic():
        sub = Subscription.objects.select_for_update().get(pk=sub.pk)
        plan = sub.plan
        if not (plan and plan.downloads_enabled):
            return _json_error("Downloads are not available on your plan.", 403)
        already = MovieDownload.objects.filter(subscription=sub, movie=movie).exists()
        used = sub.downloads.count()
        if not already and plan.download_limit and used >= plan.download_limit:
            allowance = _download_payload(request.user, movie, billing.download_allowance(request.user, sub=sub))
            allowance["allowed"] = False
            return JsonResponse(
                {"error": f"Your plan allows {plan.download_limit} downloads per term.", "download": allowance},
                status=403,
            )
        if not already:
            MovieDownload.objects.create(subscription=sub, movie=movie)

    allowance = _download_payload(request.user, movie, billing.download_allowance(request.user, sub=sub))
    return JsonResponse(
        {
            "ok": True,
            "url": movie.download_url,
            "filename": f"{movie.slug}.mp4",
            "download": allowance,
        }
    )


@require_GET
def episode_detail(request, pk):
    if not billing.has_access(request.user):
        return _paywall()
    try:
        episode = Episode.objects.get(pk=pk, series__is_published=True)
    except Episode.DoesNotExist:
        return _json_error("Episode not found.", 404)
    if episode.bunny_video_id and not episode.stream_ready:
        try:
            bunny.refresh_movie(episode)
            episode.refresh_from_db()
        except bunny.BunnyError:
            pass
    payload = episode.to_api()
    payload["series"] = {"id": episode.series.slug, "title": episode.series.title}
    return JsonResponse(payload)


@cache_page(60 * 15)
@vary_on_cookie
@vary_on_headers("Accept-Language")
@require_GET
def vj_list(request):
    vjs = (
        VJ.objects.filter(status=VJ.Status.APPROVED)
        .annotate(movie_count=Count("movies", filter=Q(movies__is_published=True)))
        .only("id", "name", "slug", "bio", "location", "languages", "photo", "is_featured", "status")
    )
    query = (request.GET.get("q") or "").strip().lower()[:100]
    payload = [vj.to_api(movie_count=vj.movie_count) for vj in vjs]
    if query:
        payload = [
            item
            for item in payload
            if query
            in " ".join([item["name"], item["bio"], item["location"], *item["languages"]]).lower()
        ]
    return JsonResponse(payload, safe=False)


@cache_page(60 * 10)
@vary_on_cookie
@vary_on_headers("Accept-Language")
@require_GET
def vj_detail(request, slug):
    try:
        vj = VJ.objects.get(slug=slug, status=VJ.Status.APPROVED)
    except VJ.DoesNotExist:
        return _json_error("VJ not found.", 404)
    movies = list(vj.movies.filter(is_published=True).select_related("vj"))
    payload = vj.to_api(movie_count=len(movies))
    access = billing.has_access(request.user)
    payload["movies"] = [_strip_stream(movie.to_api(include_cast=False), request, access) for movie in movies]
    return JsonResponse(payload)


@login_required
@require_GET
def vj_me(request):
    vj = getattr(request.user, "vj_profile", None)
    return JsonResponse({"vj": vj.to_api() if vj else None})


@login_required
@require_http_methods(["POST"])
def vj_apply(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    name = _string_field(data, "name")
    if len(name) < 2 or len(name) > 120:
        return _json_error("Enter the name viewers should see (2-120 characters).")
    location = _string_field(data, "location")[:120]
    bio = _string_field(data, "bio")[:2000]
    photo = _string_field(data, "photo")
    if photo:
        if len(photo) > 200:
            return _json_error("Photo URL is too long.")
        try:
            URLValidator(schemes=["http", "https"])(photo)
        except ValidationError:
            return _json_error("Photo must be a full http(s) URL.")

    languages = data.get("languages") or []
    if isinstance(languages, str):
        languages = languages.split(",")
    if not isinstance(languages, list):
        return _json_error("Languages must be a list or comma-separated text.")
    languages = [item.strip()[:40] for item in languages if isinstance(item, str) and item.strip()][:8]
    if not languages:
        return _json_error("Add at least one language you work in.")

    vj = getattr(request.user, "vj_profile", None)
    if vj and vj.status == VJ.Status.APPROVED:
        return _json_error("Your VJ profile is already live. Contact support to change these details.", 409)
    created = vj is None
    if created:
        vj = VJ(user=request.user)
    vj.name = name
    vj.bio = bio
    vj.location = location
    vj.languages = languages
    vj.photo = photo
    vj.status = VJ.Status.PENDING
    vj.save()
    return JsonResponse({"ok": True, "vj": vj.to_api()}, status=201 if created else 200)


@csrf_exempt
@require_http_methods(["POST"])
def bunny_webhook(request):
    secret = settings.BUNNY_WEBHOOK_SECRET
    if secret:
        provided = request.headers.get("Authorization") or request.GET.get("secret") or ""
        if provided != secret and provided != f"Bearer {secret}":
            return _json_error("Unauthorized webhook.", 401)
    payload = _json_body(request)
    if payload is None:
        return _json_error("Invalid JSON.")
    video_id = payload.get("VideoGuid") or payload.get("guid") or payload.get("VideoId")
    if not isinstance(video_id, str) or not video_id.strip() or len(video_id.strip()) > 64:
        return _json_error("Missing or invalid video id.")
    video_id = video_id.strip()
    try:
        movie = Movie.objects.get(bunny_video_id=video_id)
    except Movie.DoesNotExist:
        return JsonResponse({"ok": True, "ignored": True})
    try:
        bunny.refresh_movie(movie)
    except bunny.BunnyError:
        bunny.apply_bunny_status(
            movie,
            {
                "guid": video_id,
                "status": payload.get("Status") if payload.get("Status") is not None else payload.get("status"),
                "encodeProgress": payload.get("EncodeProgress") or payload.get("encodeProgress") or 0,
            },
        )
    return JsonResponse({"ok": True})


def _json_body(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _string_field(data, key):
    value = data.get(key)
    return value.strip() if isinstance(value, str) else ""


def _me(user):
    if not user.is_authenticated:
        return None
    account_profile = getattr(user, "account_profile", None)
    return {
        "name": user.get_full_name() or user.username,
        "email": user.email,
        "profile_picture": account_profile.picture_url if account_profile else "",
        "access": billing.access_payload(user),
        "invite_offer": Referral.invite_offer(user),
        "legal": legal_services.legal_payload(user),
    }


@never_cache
@require_GET
def me(request):
    return JsonResponse({"user": _me(request.user)})


@never_cache
@require_http_methods(["POST"])
def session_touch(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Your session has ended. Sign in to continue.", "expired": True}, status=401)
    if not request.body or (request.content_type == "multipart/form-data" and not request.POST):
        data = {}
    else:
        data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    watching = data.get("watching", True)
    if not isinstance(watching, bool):
        return _json_error("Watching status must be true or false.")
    return JsonResponse({"ok": True, "watching": watching})


@require_POST
def email_check(request):
    """Pre-flight check so the signup form can reject bad addresses before submitting."""
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    if _throttled("email-check-ip", _client_ip(request), 30, 60):
        return _json_error("Too many email checks. Wait a moment and try again.", 429)
    email = _string_field(data, "email")
    if not email:
        return _json_error("Email is required.")
    try:
        email = validate_signup_email(email)
    except EmailValidationError as exc:
        return _json_error(str(exc))
    return JsonResponse({"ok": True, "email": email})


@require_http_methods(["POST"])
def signup(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    if _throttled(
        "signup-ip", _client_ip(request), settings.EMAIL_SIGNUP_RATE_PER_HOUR, 3600
    ):
        return _json_error("Too many sign-up attempts from this network. Try again later.", 429)
    email = _string_field(data, "email").lower()
    password = _string_field(data, "password")
    if not email:
        return _json_error("Email is required.")
    try:
        email = validate_signup_email(email)
    except EmailValidationError as exc:
        return _json_error(str(exc))
    if password and len(password) < 6:
        return _json_error("Password must be at least 6 characters.")
    try:
        legal_services.validate_acceptance(
            data.get("agreements"),
            legal_services.registration_documents(),
            age_confirmed=data.get("age_confirmed") is True,
        )
    except LegalConsentError as exc:
        return _json_error(str(exc))
    invite_code = _string_field(data, "ref").upper()
    if len(invite_code) > 16:
        return _json_error("Invite codes must be 16 characters or fewer.")
    referral_profile = None
    if invite_code:
        referral_profile = ReferralProfile.objects.filter(code=invite_code).first()
        if referral_profile is None:
            return _json_error("That invite code isn't valid.")
        if ReferralProfile.invites_remaining(referral_profile.user) <= 0:
            return _json_error(
                "This invite has reached its 20-friend limit. "
                "You can still create an account without an invite code."
            )

    SignupChallenge.objects.filter(expires_at__lte=timezone.now()).exclude(
        email_key=_signup_email_key(email)
    ).delete()
    try:
        _send_signup_code(email, create=True)
    except Exception:
        logger.exception("Verification email could not be sent")
        return _json_error(
            "We couldn't send the verification email. Please try again in a moment.", 502
        )
    return JsonResponse(
        {
            "ok": True,
            "requires_verification": True,
            "message": "If a code can be sent, check your inbox and spam folder.",
        },
        status=202,
    )


def _login_account(identifier):
    exact_username = User.objects.filter(username=identifier).first()
    if exact_username is not None:
        return exact_username
    return (
        User.objects.filter(Q(username__iexact=identifier) | Q(email__iexact=identifier))
        .order_by("pk")
        .first()
    )


def _login_locked_response(state):
    retry_after = state["retry_after"]
    response = JsonResponse(
        {
            "error": (
                "Sign-in is temporarily locked after too many unsuccessful attempts. "
                f"Try again in {retry_after} seconds, or reset your password."
            ),
            "code": "login_locked",
            "retry_after": retry_after,
            "locked_until": state["locked_until"].isoformat(),
            "scope": state["scope"],
        },
        status=429,
    )
    response["Retry-After"] = str(retry_after)
    return response


def _send_login_lockout_email(user, request, retry_after):
    if user is None or not user.email:
        return
    base = settings.SITE_URL or request.build_absolute_uri("/").rstrip("/")
    reset_url = f"{base}/reset-password.html"
    minutes = max(1, (int(retry_after) + 59) // 60)
    try:
        send_mail(
            subject="Fena Tulabe sign-in temporarily locked",
            message=(
                f"Hi {user.get_full_name() or user.username},\n\n"
                "Sign-in to your Fena Tulabe account was temporarily locked after "
                "too many unsuccessful password attempts. "
                f"You can try again in about {minutes} minute(s).\n\n"
                f"If this was you, reset your password here:\n{reset_url}\n\n"
                "If you did not make these attempts, reset your password now to secure "
                "your account. This link opens the password-reset page."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
        )
    except Exception:
        logger.exception("Login lockout email failed for user %s", user.pk)


@never_cache
@require_http_methods(["POST"])
def login_view(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    identifier = (
        _string_field(data, "identifier")
        or _string_field(data, "email")
        or _string_field(data, "username")
    )
    if not identifier:
        return _json_error("Enter your username or email address.")
    if len(identifier) > 254:
        return _json_error("Enter a valid username or email address.")
    password = _string_field(data, "password")
    if not password:
        return _json_error("Enter your password.")
    ip_address = _client_ip(request)
    user = _login_account(identifier)
    locked = login_security.check(identifier, ip_address, user=user)
    if locked is not None:
        return _login_locked_response(locked)
    authenticated_user = authenticate(
        request,
        username=user.username if user is not None else identifier,
        password=password,
    )
    if authenticated_user is None:
        pending = (
            EmailVerification.objects.filter(
                user=user,
                user__is_active=False,
                verified_at__isnull=True,
            )
            .select_related("user")
            .first()
            if user is not None
            else None
        )
        if pending is not None and pending.user.check_password(password):
            return JsonResponse(
                {
                    "error": "Verify your email before logging in using the code we sent you.",
                    "needs_verification": True,
                    "email": pending.user.email,
                },
                status=403,
            )
        state = login_security.record_failure(identifier, ip_address, user=user)
        if state["locked"]:
            if state["newly_locked"] and state["scope"] == "account":
                _send_login_lockout_email(user, request, state["retry_after"])
            return _login_locked_response(state)
        message = "No matching Fena Tulabe account. Check your details or sign up."
        if state["failures"] >= 3:
            message += f" {state['remaining']} attempt(s) remain before a temporary lockout."
        return JsonResponse(
            {"error": message, "remaining": state["remaining"]},
            status=401,
        )
    request.fena_remember_login = data.get("remember") is True
    login(request, authenticated_user)
    login_security.record_success(identifier, ip_address, user=authenticated_user)
    return JsonResponse(_me(authenticated_user))


@never_cache
@login_required
@require_http_methods(["POST"])
def reauth(request):
    """Confirm the account password for sensitive actions."""
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    if _throttled("reauth-ip", _client_ip(request), 10, 300) or _throttled(
        "reauth-user", request.user.pk, 5, 300
    ):
        return _json_error("Too many attempts. Wait a few minutes and try again.", 429)
    if not request.user.check_password(_string_field(data, "password")):
        return _json_error("That password isn't correct.", 403)
    request.session["fena_password_at"] = timezone.now().timestamp()
    return JsonResponse({"ok": True})


@require_http_methods(["POST"])
def logout_view(request):
    session_key = request.session.session_key
    if session_key:
        UserDevice.objects.filter(session_key=session_key).delete()
    logout(request)
    return JsonResponse({"ok": True})


def _verification_error():
    return _json_error("That code is invalid or expired. Sign up again to get a new one.", 400)


def _verify_signup_challenge(email, code, data, request):
    now = timezone.now()
    try:
        with transaction.atomic():
            challenge = (
                SignupChallenge.objects.select_for_update()
                .filter(email_key=_signup_email_key(email))
                .first()
            )
            if challenge is None:
                return _verification_error()
            if challenge.expires_at <= now:
                challenge.delete()
                return _verification_error()
            if challenge.attempts >= settings.EMAIL_OTP_MAX_ATTEMPTS:
                return _verification_error()
            if not check_password(code, challenge.code_hash):
                challenge.attempts += 1
                challenge.save(update_fields=["attempts"])
                return _verification_error()
            if User.objects.select_for_update().filter(email__iexact=email).exists():
                challenge.delete()
                return _verification_error()
            name = _string_field(data, "name")
            password = _string_field(data, "password")
            if not name:
                return _json_error("Enter your full name.")
            if len(name) > 150:
                return _json_error("Name must be 150 characters or fewer.")
            if len(password) < 6:
                return _json_error("Password must be at least 6 characters.")
            invite_code = _string_field(data, "ref").upper()
            if len(invite_code) > 16:
                return _json_error("Invite codes must be 16 characters or fewer.")
            if invite_code:
                profile = ReferralProfile.objects.filter(code=invite_code).first()
                if profile is None:
                    return _json_error("That invite code isn't valid.")
                if ReferralProfile.invites_remaining(profile.user) <= 0:
                    return _json_error(
                        "This invite has reached its 20-friend limit. "
                        "Remove the code to create the account without it."
                    )
            try:
                legal_services.validate_acceptance(
                    data.get("agreements"),
                    legal_services.registration_documents(),
                    age_confirmed=data.get("age_confirmed") is True,
                )
            except LegalConsentError as exc:
                return _json_error(str(exc))
            username = email
            if len(username) > 150 or User.objects.filter(username__iexact=username).exists():
                username = f"{email.split('@')[0][:120]}-{secrets.token_hex(2)}"
            user = User.objects.create_user(
                username=username, email=email, password=password, first_name=name[:150]
            )
            try:
                legal_services.record_acceptances(
                    user,
                    data.get("agreements"),
                    request=request,
                    scope="registration",
                    source=legal_services.AgreementAcceptance.Source.REGISTRATION,
                    age_confirmed=data.get("age_confirmed") is True,
                    marketing_emails=data.get("marketing_emails") is True,
                )
            except LegalConsentError as exc:
                return _json_error(str(exc))
            challenge.delete()
            _apply_referral(user, _string_field(data, "ref").upper())
            billing.start_trial(user)
    except IntegrityError:
        return _verification_error()
    return JsonResponse({"ok": True, "message": "Email verified. You can log in now."})


def _verify_legacy_email(email, code, data, request):
    with transaction.atomic():
        verification = (
            EmailVerification.objects.select_for_update()
            .filter(
                user__email__iexact=email,
                user__is_active=False,
                verified_at__isnull=True,
            )
            .select_related("user")
            .first()
        )
        if verification is None:
            return _verification_error()
        if verification.expires_at <= timezone.now():
            return _verification_error()
        if verification.attempts >= settings.EMAIL_OTP_MAX_ATTEMPTS:
            return _verification_error()
        if not check_password(code, verification.code_hash):
            verification.attempts += 1
            verification.save(update_fields=["attempts"])
            return _verification_error()
        try:
            legal_services.validate_acceptance(
                data.get("agreements"),
                legal_services.registration_documents(),
                age_confirmed=data.get("age_confirmed") is True,
            )
        except LegalConsentError as exc:
            return _json_error(str(exc))
        user = _verify_account(verification.user)
        try:
            legal_services.record_acceptances(
                user,
                data.get("agreements"),
                request=request,
                scope="registration",
                source=legal_services.AgreementAcceptance.Source.REGISTRATION,
                age_confirmed=data.get("age_confirmed") is True,
                marketing_emails=data.get("marketing_emails") is True,
            )
        except LegalConsentError as exc:
            return _json_error(str(exc))
    if user is None:
        return _verification_error()
    return JsonResponse({"ok": True, "message": "Email verified. You can log in now."})


@never_cache
@require_POST
def verify_email_code(request):
    """Report whether a signup code is correct without creating the account yet."""
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    if _throttled("verify-ip", _client_ip(request), 30, 3600):
        return _json_error("Too many verification attempts. Try again later.", 429)
    email = _string_field(data, "email").lower()
    code = _string_field(data, "code")
    if not email or not code:
        return _json_error("Email and code are required.")
    if len(code) != 6 or not code.isdigit():
        return _json_error("Enter the 6-digit code from the email.")
    try:
        validate_email(email)
    except ValidationError:
        return _json_error("Enter a valid email address, like you@example.com.")

    generic = "That code is invalid or expired. Request a new one."
    locked_message = "Too many incorrect attempts. Request a new code after this one expires."
    now = timezone.now()
    with transaction.atomic():
        challenge = (
            SignupChallenge.objects.select_for_update()
            .filter(email_key=_signup_email_key(email))
            .first()
        )
        if challenge is None:
            return JsonResponse({"ok": True, "verified": False, "error": generic})
        if challenge.expires_at <= now:
            challenge.delete()
            return JsonResponse({"ok": True, "verified": False, "error": generic})
        if challenge.attempts >= settings.EMAIL_OTP_MAX_ATTEMPTS:
            return JsonResponse(
                {"ok": True, "verified": False, "locked": True, "error": locked_message}
            )
        if not check_password(code, challenge.code_hash):
            challenge.attempts += 1
            challenge.save(update_fields=["attempts"])
            locked = challenge.attempts >= settings.EMAIL_OTP_MAX_ATTEMPTS
            return JsonResponse(
                {
                    "ok": True,
                    "verified": False,
                    "locked": locked,
                    "error": locked_message if locked else generic,
                }
            )
    return JsonResponse({"ok": True, "verified": True})


@never_cache
@require_POST
def verify_email(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    if _throttled("verify-ip", _client_ip(request), 30, 3600):
        return _json_error("Too many verification attempts. Try again later.", 429)
    email = _string_field(data, "email").lower()
    code = _string_field(data, "code")
    if not email or not code:
        return _json_error("Email and code are required.")
    if len(code) != 6 or not code.isdigit():
        return _json_error("Enter the 6-digit code from the email.")
    try:
        validate_email(email)
    except ValidationError:
        return _json_error("Enter a valid email address, like you@example.com.")

    if SignupChallenge.objects.filter(email_key=_signup_email_key(email)).exists():
        return _verify_signup_challenge(email, code, data, request)
    return _verify_legacy_email(email, code, data, request)


@require_POST
def verify_email_resend(request):
    """Send a fresh code without revealing whether the address has an account."""
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    email = _string_field(data, "email").lower()
    if not email:
        return _json_error("Email is required.")
    try:
        validate_email(email)
    except ValidationError:
        return _json_error("Enter a valid email address, like you@example.com.")
    generic = JsonResponse(
        {
            "ok": True,
            "message": (
                "If that address still needs verification, a new code is on its way. "
                "Check your inbox and spam folder."
            ),
        }
    )
    if _throttled("otp-resend-ip", _client_ip(request), 10, 3600):
        return generic
    if _throttled("otp-resend-email", email, 5, 3600):
        return generic
    try:
        _send_signup_code(email, create=False)
    except Exception:
        logger.exception("Verification email resend failed for %s", email)
    return generic


GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


def _google_redirect_uri(request):
    return settings.GOOGLE_REDIRECT_URI or request.build_absolute_uri(reverse("google-callback"))


def _google_error(reason):
    logger.warning("Google sign-in failed: %s", reason)
    return redirect("/login.html?error=google")


def _google_enabled():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


@require_GET
def google_login(request):
    """Send the browser to Google's consent screen (server-side OAuth flow)."""
    if not _google_enabled():
        return _google_error("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not set")
    next_url = request.GET.get("next", "").strip()

    if next_url:
        if not url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            next_url = ""
        elif not next_url.startswith(("http://", "https://", "/")):
            next_url = f"/{next_url}"
    state = secrets.token_urlsafe(32)
    request.session["google_oauth"] = {
        "state": state,
        "next": next_url,
        "ref": (request.GET.get("ref") or "").strip().upper(),
        "remember": request.GET.get("remember") == "1",
    }
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": _google_redirect_uri(request),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    return redirect(f"{GOOGLE_AUTHORIZE_URL}?{urlencode(params)}")


@require_GET
def google_callback(request):
    """Verify Google's code, then log in or create the matching site account."""
    saved = request.session.pop("google_oauth", None) or {}
    if request.GET.get("error"):
        return _google_error(f"Google returned {request.GET.get('error')}")
    state = request.GET.get("state", "")
    code = request.GET.get("code", "")
    if not saved or not state or not secrets.compare_digest(saved.get("state", ""), state):
        return _google_error("OAuth state mismatch")
    if not code:
        return _google_error("Missing authorization code")
    try:
        token_response = requests.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "redirect_uri": _google_redirect_uri(request),
                "grant_type": "authorization_code",
            },
            timeout=15,
        )
        token_response.raise_for_status()
        token_payload = token_response.json()
        access_token = token_payload.get("access_token") if isinstance(token_payload, dict) else None
        if not isinstance(access_token, str) or not access_token:
            raise ValueError("no access token in response")
        profile_response = requests.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
        profile_response.raise_for_status()
        profile = profile_response.json()
        if not isinstance(profile, dict):
            raise ValueError("invalid Google profile response")
    except (requests.RequestException, ValueError) as exc:
        return _google_error(f"token exchange failed: {exc}")

    raw_email = profile.get("email")
    email = raw_email.strip().lower() if isinstance(raw_email, str) else ""
    verified = profile.get("email_verified")
    if not email or len(email) > 254 or not (verified is True or str(verified).lower() == "true"):
        return _google_error("Google account has no verified email")
    try:
        validate_email(email)
    except ValidationError:
        return _google_error("Google account has an invalid email")
    raw_name = profile.get("name") or profile.get("given_name")
    name = (raw_name.strip() if isinstance(raw_name, str) else email.split("@")[0])[:150]

    SignupChallenge.objects.filter(email_key=_signup_email_key(email)).delete()
    user = User.objects.filter(email__iexact=email).order_by("id").first()
    if user is None:
        request.session["google_pending_signup"] = {
            "email": email,
            "name": name,
            "ref": saved.get("ref", ""),
            "remember": saved.get("remember") is True,
            "next": saved.get("next") or "/",
        }
        return redirect("/legal/google-consent/")
    if not user.is_active:
        user.is_active = True
        user.save(update_fields=["is_active"])
        billing.start_trial(user)
    if not user.first_name:
        user.first_name = name
        user.save(update_fields=["first_name"])

    request.fena_remember_login = saved.get("remember") is True
    login(request, user)

    next_url = saved.get("next") or "/"
    if not next_url.startswith(("http://", "https://", "/")):
        next_url = f"/{next_url}"
    if legal_services.pending_documents(user, "registration"):
        next_url = f"/legal/agreements/?{urlencode({'next': next_url})}"

    return redirect(next_url)


def complete_google_signup(request):
    pending = request.session.get("google_pending_signup")
    acceptance = request.session.get("google_registration_acceptance")
    if not pending or not acceptance:
        return _google_error("expired Google sign-up consent")
    email = (pending.get("email") or "").strip().lower()
    name = (pending.get("name") or email.split("@")[0]).strip()[:150]
    try:
        legal_services.validate_acceptance(
            acceptance.get("agreements"),
            legal_services.registration_documents(),
            age_confirmed=acceptance.get("age_confirmed") is True,
        )
    except LegalConsentError as exc:
        return _google_error(str(exc))
    try:
        with transaction.atomic():
            user = User.objects.filter(email__iexact=email).order_by("id").first()
            created = user is None
            if created:
                username = email
                if len(username) > 150 or User.objects.filter(username__iexact=username).exists():
                    username = f"{email.split('@')[0][:120]}-{secrets.token_hex(2)}"
                user = User.objects.create_user(username=username, email=email, password=None, first_name=name)
                legal_services.record_acceptances(
                    user,
                    acceptance.get("agreements"),
                    request=request,
                    scope="registration",
                    source=legal_services.AgreementAcceptance.Source.REGISTRATION,
                    age_confirmed=acceptance.get("age_confirmed") is True,
                    marketing_emails=acceptance.get("marketing_emails") is True,
                )
                _apply_referral(user, pending.get("ref"))
                billing.start_trial(user)
            elif not user.is_active:
                user.is_active = True
                user.save(update_fields=["is_active"])
                billing.start_trial(user)
    except (IntegrityError, LegalConsentError) as exc:
        return _google_error(str(exc))

    request.session.pop("google_pending_signup", None)
    request.session.pop("google_registration_acceptance", None)
    request.fena_remember_login = pending.get("remember") is True
    login(request, user)
    next_url = pending.get("next") or "/"
    if not next_url.startswith(("http://", "https://", "/")):
        next_url = f"/{next_url}"
    if legal_services.pending_documents(user, "registration"):
        next_url = f"/legal/agreements/?{urlencode({'next': next_url})}"
    return redirect(next_url)



    


NEW_RELEASE_LIMIT = 12


def _new_releases():
    return Movie.objects.filter(is_published=True, tag_new=True)


@login_required
@require_GET
def notifications_list(request):
    """Latest new titles plus how many landed since this account last looked."""
    items = list(_new_releases().select_related("vj").order_by("-created_at")[:NEW_RELEASE_LIMIT])
    state = ReleaseNotificationState.objects.filter(user=request.user).first()
    unseen = _new_releases()
    if state is not None:
        unseen = unseen.filter(created_at__gt=state.seen_at)
    return JsonResponse(
        {
            "unread": unseen.count(),
            "items": [
                {
                    "id": movie.slug,
                    "title": movie.title,
                    "desc": movie.description,
                    "vj": movie.vj.name if movie.vj and movie.vj.is_public else "",
                    "poster": movie.poster_url,
                    "year": movie.year,
                    "type": movie.kind,
                    "added_at": movie.created_at.isoformat(),
                }
                for movie in items
            ],
        }
    )


@login_required
@require_http_methods(["POST"])
def notifications_seen(request):
    ReleaseNotificationState.objects.update_or_create(
        user=request.user, defaults={"seen_at": timezone.now()}
    )
    return JsonResponse({"ok": True})


@never_cache
@login_required
@require_GET
def device_list(request):
    now = timezone.now()
    valid = list(Session.objects.filter(expire_date__gt=now).values_list("session_key", flat=True))
    request.user.devices.exclude(session_key__in=valid).delete()
    enforce_device_limit(request.user, request.session.session_key)
    devices = request.user.devices.filter(session_key__in=valid)
    return JsonResponse(
        [device.to_api(request.session.session_key) for device in devices], safe=False
    )


@login_required
@require_http_methods(["POST"])
@reauth_required
def device_revoke(request, pk):
    try:
        device = request.user.devices.get(pk=pk)
    except UserDevice.DoesNotExist:
        return _json_error("Device not found.", 404)
    if device.session_key == request.session.session_key:
        return _json_error("Use log out to end this session.", 400)
    Session.objects.filter(session_key=device.session_key).delete()
    device.delete()
    return JsonResponse({"ok": True})


@never_cache
@login_required
@require_GET
def referral_me(request):
    profile = ReferralProfile.for_user(request.user)
    payload = profile.to_api()
    payload["signup_url"] = request.build_absolute_uri("/signup.html") + f"?ref={profile.code}"
    return JsonResponse(payload)


@require_http_methods(["POST"])
def password_reset_request(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    email = _string_field(data, "email").lower()
    if not email:
        return _json_error("Email is required.")
    # Always answer identically so this endpoint can't be used to enumerate accounts.
    generic = JsonResponse({"ok": True})
    try:
        validate_email(email)
    except ValidationError:
        return generic
    try:
        user = User.objects.get(email__iexact=email)
    except (User.DoesNotExist, User.MultipleObjectsReturned):
        return generic
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    # SITE_URL fixes the link for emails (e.g. https://fenatulabe.com); otherwise
    # it follows whatever host the request arrived on.
    base = settings.SITE_URL or request.build_absolute_uri("/").rstrip("/")
    link = f"{base}/reset-password.html?uid={uid}&token={token}"
    minutes = max(1, settings.PASSWORD_RESET_TIMEOUT // 60)
    try:
        send_mail(
            subject="Reset your Fena Tulabe password",
            message=(
                f"Hi {user.get_full_name() or user.username},\n\n"
                f"Open this link to choose a new password:\n{link}\n\n"
                f"It expires in {minutes} minutes. "
                "If you didn't request a reset, you can safely ignore this email."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
        )
    except Exception:
        # SMTP hiccups must not turn into a 500 or reveal that the account exists.
        logger.exception("Password reset email failed for user %s", user.pk)
    return generic


@require_http_methods(["POST"])
def password_reset_confirm(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    uid = _string_field(data, "uid")
    token = _string_field(data, "token")
    password = _string_field(data, "password")
    if len(password) < 6:
        return _json_error("Password must be at least 6 characters.")
    try:
        user = User.objects.get(pk=force_str(urlsafe_base64_decode(uid)))
    except (User.DoesNotExist, ValueError, TypeError, UnicodeDecodeError):
        return _json_error("This reset link is invalid.", 400)
    if not default_token_generator.check_token(user, token):
        return _json_error("This reset link is invalid or has expired.", 400)
    user.set_password(password)
    user.save(update_fields=["password"])
    return JsonResponse({"ok": True})


@never_cache
@login_required
@require_GET
def watchlist_list(request):
    items = request.user.watchlist_items.select_related("movie", "movie__vj").filter(movie__is_published=True)
    access = billing.has_access(request.user)
    return JsonResponse(
        [_strip_stream(item.movie.to_api(include_cast=False), request, access) for item in items],
        safe=False,
    )


@login_required
@require_http_methods(["POST"])
def watchlist_add(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    slug = _string_field(data, "id")
    if not slug or len(slug) > 50:
        return _json_error("Choose a valid title.", 400)
    try:
        movie = Movie.objects.get(slug=slug, is_published=True)
    except Movie.DoesNotExist:
        return _json_error("Title not found.", 404)
    _, created = WatchlistItem.objects.get_or_create(user=request.user, movie=movie)
    return JsonResponse({"ok": True, "added": created}, status=201 if created else 200)


@login_required
@require_http_methods(["DELETE"])
def watchlist_remove(request, slug):
    deleted, _ = WatchlistItem.objects.filter(user=request.user, movie__slug=slug).delete()
    if not deleted:
        return _json_error("That title is not in your watchlist.", 404)
    return JsonResponse({"ok": True})


@login_required
@require_http_methods(["POST"])
@reauth_required
def profile_update(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    name = _string_field(data, "name")
    email = _string_field(data, "email").lower()
    if not name or not email:
        return _json_error("Name and email are required.")
    if len(name) > 150:
        return _json_error("Name must be 150 characters or fewer.")
    if len(email) > 254:
        return _json_error("Email must be 254 characters or fewer.")
    try:
        validate_email(email)
    except ValidationError:
        return _json_error("Enter a valid email address, like you@example.com.")
    if User.objects.filter(
        Q(email__iexact=email) | Q(username__iexact=email)
    ).exclude(pk=request.user.pk).exists():
        return _json_error("That email already has a Fena Tulabe account.")
    user = request.user
    email_changed = user.email.lower() != email
    user.first_name = name
    user.email = email
    if len(email) <= 150:
        user.username = email
    user.save(update_fields=["first_name", "email", "username"])
    if "marketing_emails" in data:
        legal_services.set_marketing_emails(user, data.get("marketing_emails") is True)
    if email_changed:
        other_devices = user.devices.exclude(session_key=request.session.session_key)
        Session.objects.filter(session_key__in=other_devices.values_list("session_key", flat=True)).delete()
        other_devices.delete()
    return JsonResponse(_me(user))


@login_required
@require_http_methods(["POST"])
@reauth_required
def profile_picture_update(request):
    if os.getenv("VERCEL"):
        return _json_error(
            "Profile picture uploads require a deployment with writable media storage.",
            503,
        )
    uploaded_image = request.FILES.get("image")
    if uploaded_image and uploaded_image.size > ProfilePictureUploadForm.MAX_SIZE:
        return _json_error("Choose an image smaller than 5 MB.")
    form = ProfilePictureUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return _json_error(form.errors.get("image", ["Choose a valid image."])[0])

    profile, _ = AccountProfile.objects.get_or_create(user=request.user)
    old_picture = profile.picture
    profile.picture = form.cleaned_data["image"]
    profile.save(update_fields=["picture"])
    if old_picture and old_picture.name != profile.picture.name:
        old_picture.delete(save=False)
    return JsonResponse(_me(request.user))


def _payment_payload(payment):
    return {
        "reference": payment.merchant_reference,
        "order_tracking_id": payment.order_tracking_id,
        "plan": payment.plan.code,
        "plan_name": payment.plan.name,
        "amount": float(payment.amount),
        "discount": float(payment.discount_amount),
        "currency": payment.currency,
        "status": payment.status,
        "created_at": payment.created_at.isoformat(),
    }


def _find_payment(params, user=None):
    """Pesapal names its query params OrderTrackingId/MerchantReference; our own pages use snake_case."""
    tracking = (params.get("order_tracking_id") or params.get("OrderTrackingId") or "").strip()
    reference = (params.get("merchant_reference") or params.get("MerchantReference") or "").strip()
    payments = Payment.objects.select_related("plan", "subscription")
    if user is not None:
        payments = payments.filter(user=user)
    if tracking:
        return payments.filter(order_tracking_id=tracking).first()
    if reference:
        return payments.filter(merchant_reference=reference).first()
    return None


@require_GET
def billing_plans(request):
    plans = Plan.objects.filter(is_active=True)
    return JsonResponse([plan.to_api() for plan in plans], safe=False)


@never_cache
@login_required
@require_GET
def billing_me(request):
    payments = request.user.payments.select_related("plan")[:20]
    return JsonResponse(
        {
            "access": billing.access_payload(request.user),
            "trial_days": settings.TRIAL_DAYS,
            "payments": [_payment_payload(payment) for payment in payments],
        }
    )


@login_required
@require_http_methods(["POST"])
@reauth_required
def billing_checkout(request):
    data = _json_body(request)
    if data is None:
        return _json_error("Invalid JSON.")
    try:
        plan = Plan.objects.get(code=_string_field(data, "plan"), is_active=True)
    except Plan.DoesNotExist:
        return _json_error("Choose one of the listed plans.", 404)
    user = request.user
    if not user.email:
        return _json_error("Add an email address to your account before paying.")
    try:
        legal_services.record_acceptances(
            user,
            data.get("agreements"),
            request=request,
            scope="checkout",
            source=legal_services.AgreementAcceptance.Source.CHECKOUT,
            age_confirmed=data.get("age_confirmed") is True,
        )
    except LegalConsentError as exc:
        return JsonResponse({"error": str(exc), "legal": legal_services.legal_payload(user)}, status=400)
    discount = Referral.discount_for(user, plan)
    payment = Payment.objects.create(
        user=user,
        plan=plan,
        amount=plan.price_usd - discount,
        discount_amount=discount,
        merchant_reference=uuid.uuid4().hex,
    )
    base = request.build_absolute_uri("/").rstrip("/")
    try:
        order = pesapal.submit_order(
            payment,
            user,
            callback_url=f"{base}/payment-return.html",
            cancellation_url=f"{base}/plans.html",
        )
    except pesapal.PesapalError as exc:
        payment.status = Payment.Status.FAILED
        payment.raw = {"error": str(exc)}
        payment.save(update_fields=["status", "raw", "updated_at"])
        return JsonResponse(
            {
                "error": (
                    "Pesapal payments are still being set up. "
                    "Online payments will be enabled once our Pesapal account is approved."
                ),
                "code": "payments_unavailable",
            },
            status=503,
        )
    payment.order_tracking_id = order["order_tracking_id"]
    payment.raw = order
    payment.save(update_fields=["order_tracking_id", "raw", "updated_at"])
    return JsonResponse(
        {
            "redirect_url": order["redirect_url"],
            "order_tracking_id": order["order_tracking_id"],
            "reference": payment.merchant_reference,
        }
    )


@login_required
@require_GET
def billing_verify(request):
    """Called by payment-return.html after Pesapal redirects the payer back to us."""
    payment = _find_payment(request.GET, user=request.user)
    if payment is None:
        return _json_error("We could not find that payment.", 404)
    if not payment.order_tracking_id:
        return _json_error("That payment was never submitted to Pesapal.", 400)
    try:
        payload = pesapal.transaction_status(payment.order_tracking_id)
    except pesapal.PesapalError as exc:
        return _json_error(f"Could not confirm the payment yet: {exc}", 502)
    billing.apply_status(payment, payload)
    return JsonResponse(
        {"payment": _payment_payload(payment), "access": billing.access_payload(request.user)}
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
def billing_ipn(request):
    """Pesapal's instant payment notification. Never trusted on its own — we re-check their API."""
    payment = _find_payment(request.GET)
    if payment is None or not payment.order_tracking_id:
        # Nothing to act on; 200 stops Pesapal retrying a reference we do not know.
        return JsonResponse({"ok": True, "ignored": True})
    try:
        payload = pesapal.transaction_status(payment.order_tracking_id)
    except pesapal.PesapalError:
        # Non-200 makes Pesapal retry, which is what we want for a transient failure.
        return JsonResponse({"ok": False}, status=502)
    billing.apply_status(payment, payload)
    return JsonResponse({"ok": True, "status": payment.status})
