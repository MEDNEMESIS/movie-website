from django.urls import path

from . import views

app_name = "legal_api"

urlpatterns = [
    path("accept/", views.accept_api, name="accept"),
    path("cookies/", views.cookie_preferences, name="cookies"),
    path("account/deletion/", views.account_deletion, name="account-deletion"),
]
