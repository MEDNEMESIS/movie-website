"""Cache hints for static files served by WhiteNoise.

Own assets are requested with a ``?v=`` cache-buster (or have ``-720.webp``-style
names), so they can be cached for a year. Anything else (admin/Jazzmin) keeps
WhiteNoise's short default so a framework upgrade is picked up quickly.
"""

from django.conf import settings

_IMMUTABLE_FILES = {
    "/static/style.css",
    "/static/app.js",
    "/static/player.js",
    "/static/data.js",
    "/static/hls.min.js",
}

_IMMUTABLE_PREFIXES = (
    "/static/fonts/",
    "/static/vendor/",
    "/static/img/",
)


def immutable_file_test(path, url):
    if settings.DEBUG:
        return False
    return url in _IMMUTABLE_FILES or url.startswith(_IMMUTABLE_PREFIXES)
