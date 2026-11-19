from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, re_path

from catalog.frontend import serve_frontend

admin.site.site_header = "Fena Tulabe Admin"
admin.site.site_title = "Fena Tulabe"
admin.site.index_title = "Add movies and manage the catalog"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("catalog.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

urlpatterns += [
    path("", serve_frontend, {"page": "index.html"}),
    re_path(r"^(?P<page>.+)$", serve_frontend),
]
