"""Vercel serverless WSGI entry point for the Django project.

Re-exports the Django WSGI application so @vercel/python can route
HTTP requests to it. DJANGO_SETTINGS_MODULE is set here so the
builder does not depend on it being present in the runtime environment.
"""
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

from django.core.wsgi import get_wsgi_application  # noqa: E402

application = get_wsgi_application()  # noqa: E302

__all__ = ["application"]
