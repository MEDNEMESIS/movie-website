from django.urls import path

from . import views

app_name = "legal"

urlpatterns = [
    path("", views.agreement_list, name="index"),
    path("agreements/", views.agreement_acceptance, name="agreements"),
    path("google-consent/", views.google_consent, name="google-consent"),
    path("copyright-complaint/", views.copyright_complaint, name="copyright-complaint"),
    path("request/", views.rights_request, name="request"),
    path("<slug:code>/", views.agreement_detail, name="document"),
]
