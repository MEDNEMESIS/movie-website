from pathlib import Path
import os
import sys

import dj_database_url
from dotenv import load_dotenv

from config.whitenoise_cache import immutable_file_test

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-change-me")
DEBUG = os.getenv("DEBUG", "True").lower() in {"1", "true", "yes"}
ALLOWED_HOSTS = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",") if h.strip()]

# Full origins (scheme + host) that are allowed to submit CSRF-protected forms.
# Required in production, e.g. https://fenatulabe.com  https://www.fenatulabe.com
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]

# Vercel preview/production URLs use *.vercel.app hostnames that change per deploy.
if os.getenv("VERCEL"):
    if ".vercel.app" not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(".vercel.app")
    if "https://*.vercel.app" not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append("https://*.vercel.app")

INSTALLED_APPS = [
    "jazzmin",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "catalog",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "catalog.middleware.SplitAdminSessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "catalog.middleware.RememberMeMiddleware",
    "catalog.middleware.SessionIdleTimeoutMiddleware",
    "catalog.middleware.DeviceSessionMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        # WAL lets page reads continue while writes happen, and the longer
        # timeout absorbs short write bursts (device tracking + page APIs).
        "OPTIONS": {
            "timeout": 20,
            "init_command": "PRAGMA journal_mode=WAL",
        },
    }
}

# Production/serverless hosts (e.g. Vercel) use Postgres over DATABASE_URL.
# Neon example: postgres://user:pass@host/db?sslmode=require
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL:
    DATABASES["default"] = dj_database_url.parse(DATABASE_URL, conn_max_age=0)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# PBKDF2's high iteration count otherwise dominates test runtime (seconds per user).
if "test" in sys.argv:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Kampala"
USE_I18N = True
USE_TZ = True

LOGIN_URL = "/login.html"

# Public base URL used in outgoing emails (password-reset links). Leave empty to
# reuse the host of the incoming request. Example: https://fenatulabe.com
SITE_URL = os.getenv("SITE_URL", "").strip().rstrip("/")

# Signup protection: syntax check (email-validator), disposable-domain blocklist
# and an MX lookup, then a hashed 6-digit code the user must enter. The code is
# short-lived and capped by attempts so it can't be brute-forced.
EMAIL_DNS_CHECK = os.getenv("EMAIL_DNS_CHECK", "True").lower() in {"1", "true", "yes"}
EMAIL_OTP_MINUTES = int(os.getenv("EMAIL_OTP_MINUTES", "10"))
EMAIL_OTP_MAX_ATTEMPTS = int(os.getenv("EMAIL_OTP_MAX_ATTEMPTS", "5"))
EMAIL_OTP_RESEND_SECONDS = int(os.getenv("EMAIL_OTP_RESEND_SECONDS", "60"))
EMAIL_SIGNUP_RATE_PER_HOUR = int(os.getenv("EMAIL_SIGNUP_RATE_PER_HOUR", "10"))

# Two-cookie sign-in. The session cookie is always a browser-session cookie
# (no Max-Age), ends after 30 minutes without a request and never lives more
# than 12 hours. "Remember me" adds a separate HttpOnly token cookie with a
# rotating selector/validator value that lasts 30 days and silently starts a
# fresh, low-trust session after the browser closes. Staff /admin/ sessions
# idle out after 15 minutes. Override with the matching environment variables.
SESSION_IDLE_MINUTES = int(os.getenv("SESSION_IDLE_MINUTES", "30"))
SESSION_ABSOLUTE_HOURS = int(os.getenv("SESSION_ABSOLUTE_HOURS", "12"))
SESSION_REMEMBER_DAYS = int(os.getenv("SESSION_REMEMBER_DAYS", "30"))
ADMIN_SESSION_IDLE_MINUTES = int(os.getenv("ADMIN_SESSION_IDLE_MINUTES", "15"))
# A remember token may be replayed once within this window right after rotation
# (parallel tab loads), after which a mismatch is treated as token theft.
REMEMBER_TOKEN_GRACE_SECONDS = int(os.getenv("REMEMBER_TOKEN_GRACE_SECONDS", "120"))
# The player renews this short lease every minute; while it is fresh the idle
# clock is paused, so a film longer than the idle window never signs anyone out.
WATCH_LEASE_SECONDS = int(os.getenv("WATCH_LEASE_SECONDS", "180"))

# How many devices may stay signed in to one account at the same time. A new
# sign-in beyond the limit ends the session that has been unused the longest.
MAX_SIGNED_IN_DEVICES = int(os.getenv("MAX_SIGNED_IN_DEVICES", "5"))

# Sign in with Google (server-side OAuth). Create an OAuth client at
# https://console.cloud.google.com/apis/credentials and register
# <site>/api/auth/google/callback/ as an authorized redirect URI.
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
# Optional fixed callback URL; defaults to the host handling the request.
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", "").strip()

# Email — used to send password-reset links.
# Defaults to the console backend so links print to the Django console/log in local dev.
# In production set EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend + SMTP vars.
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() in {"1", "true", "yes"}
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
# Keep a slow/unreachable SMTP server from stalling the request (serverless timeouts).
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "15"))
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Fena Tulabe <no-reply@fenatulabe.demo>")
# How long a reset link stays valid (seconds). Default: 1 hour.
PASSWORD_RESET_TIMEOUT = int(os.getenv("PASSWORD_RESET_TIMEOUT", "3600"))

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# WhiteNoise serves collected static files when DEBUG is off (gunicorn, Vercel).
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
# Versioned app assets get a one-year immutable cache; admin assets keep the
# 60-second default so framework upgrades are not pinned behind a stale CSS file.
WHITENOISE_MAX_AGE = 60
WHITENOISE_IMMUTABLE_FILE_TEST = immutable_file_test
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024 * 50
FILE_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024 * 10

BUNNY_LIBRARY_ID = os.getenv("BUNNY_LIBRARY_ID", "").strip()
BUNNY_API_KEY = os.getenv("BUNNY_API_KEY", "").strip()
BUNNY_CDN_HOSTNAME = os.getenv("BUNNY_CDN_HOSTNAME", "").strip()
BUNNY_WEBHOOK_SECRET = os.getenv("BUNNY_WEBHOOK_SECRET", "").strip()

# --- Pesapal billing ---
# PESAPAL_ENV: "sandbox" (cybqa.pesapal.com) or "live" (pay.pesapal.com).
# Keys come from https://dashboard.pesapal.com -> Settings -> API Keys (sandbox has its own).
# PESAPAL_IPN_ID is returned once by: python manage.py pesapal_register_ipn <public-ipn-url>
PESAPAL_ENV = os.getenv("PESAPAL_ENV", "sandbox").strip().lower()
PESAPAL_CONSUMER_KEY = os.getenv("PESAPAL_CONSUMER_KEY", "").strip()
PESAPAL_CONSUMER_SECRET = os.getenv("PESAPAL_CONSUMER_SECRET", "").strip()
PESAPAL_IPN_ID = os.getenv("PESAPAL_IPN_ID", "").strip()

# Free days granted to a brand-new account. Set to 0 to disable the trial.
TRIAL_DAYS = int(os.getenv("TRIAL_DAYS", "7"))

JAZZMIN_SETTINGS = {
    "site_title": "Fena Tulabe",
    "site_header": "Fena Tulabe Admin",
    "site_brand": "Fena Tulabe",
    "welcome_sign": "Welcome to Fena Tulabe",
    "copyright": "Fena Tulabe",
    "search_model": ["catalog.Movie"],
    "topmenu_links": [
        # Opens the public site exactly as viewers get it, in a new tab.
        {"name": "View live site", "url": "/", "new_window": True, "icon": "fas fa-globe"},
    ],
    # Same link in the avatar menu, which stays visible on narrow screens.
    "usermenu_links": [
        {"name": "View live site", "url": "/", "new_window": True, "icon": "fas fa-globe"},
    ],
    "navigation": [
        {"name": "Catalog", "icon": "fas fa-film", "models": ["catalog.Movie", "catalog.VJ"]},
        {"name": "Billing", "icon": "fas fa-credit-card", "models": ["catalog.Plan", "catalog.Subscription", "catalog.MovieDownload", "catalog.Payment"]},
        {"name": "Growth", "icon": "fas fa-gift", "models": ["catalog.ReferralProfile", "catalog.Referral", "catalog.UserDevice"]},
        {"name": "Auth & permissions", "icon": "fas fa-users", "app": "auth"},
    ],
}

JAZZMIN_UI_TWEAKS = {
    "theme": "darkly",
    "dark_mode_theme": "darkly",
    "navbar": "navbar-dark",
    "sidebar": "sidebar-dark-success",
    "accent": "accent-success",
}

# Behind nginx terminating HTTPS, tell Django the original scheme and harden cookies.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Django's default ("same-origin") strips the Referer on cross-origin requests,
# which Bunny's pull zone rejects with 403 for the custom player's HLS requests.
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = os.getenv("SECURE_SSL_REDIRECT", "True").lower() in {"1", "true", "yes"}
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
