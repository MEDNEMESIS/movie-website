from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, re_path

from catalog.admin_auth import (
    AdminPasswordResetConfirmView,
    AdminPasswordResetDoneView,
    AdminPasswordResetView,
)
from catalog.frontend import not_found, serve_frontend

admin.site.site_header = "Fena Tulabe Admin"
admin.site.site_title = "Fena Tulabe"
admin.site.index_title = "Add movies and manage the catalog"

urlpatterns = [
    # Must come before admin.site.urls: its catch-all would otherwise swallow
    # these paths. The admin login template links to admin_password_reset.
    path("admin/password_reset/", AdminPasswordResetView.as_view(), name="admin_password_reset"),
    path(
        "admin/password_reset/done/",
        AdminPasswordResetDoneView.as_view(),
        name="admin_password_reset_done",
    ),
    path(
        "admin/reset/<uidb64>/<token>/",
        AdminPasswordResetConfirmView.as_view(),
        name="admin_password_reset_confirm",
    ),
    path("admin/", admin.site.urls),
    path("api/", include("catalog.urls")),
    path("api/legal/", include("legal.api_urls")),
    path("legal/", include("legal.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

urlpatterns += [
    path("", serve_frontend, {"page": "index.html"}),
    re_path(r"^(?P<page>.+)$", serve_frontend),
]

handler404 = "catalog.frontend.not_found"
