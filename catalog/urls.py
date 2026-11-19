from django.urls import path

from . import views

urlpatterns = [
    path("movies/", views.movie_list, name="movie-list"),
    path("movies/<slug:slug>/", views.movie_detail, name="movie-detail"),
    path("episodes/<int:pk>/", views.episode_detail, name="episode-detail"),
    path("vjs/", views.vj_list, name="vj-list"),
    path("vjs/me/", views.vj_me, name="vj-me"),
    path("vjs/apply/", views.vj_apply, name="vj-apply"),
    path("vjs/<slug:slug>/", views.vj_detail, name="vj-detail"),
    path("bunny/webhook/", views.bunny_webhook, name="bunny-webhook"),
    path("auth/me/", views.me, name="auth-me"),
    path("auth/signup/", views.signup, name="auth-signup"),
    path("auth/login/", views.login_view, name="auth-login"),
    path("auth/logout/", views.logout_view, name="auth-logout"),
    path("auth/devices/", views.device_list, name="device-list"),
    path("auth/devices/<int:pk>/revoke/", views.device_revoke, name="device-revoke"),
    path("referrals/", views.referral_me, name="referral-me"),
    path("auth/password-reset/", views.password_reset_request, name="password-reset"),
    path("auth/password-reset-confirm/", views.password_reset_confirm, name="password-reset-confirm"),
    path("watchlist/", views.watchlist_list, name="watchlist-list"),
    path("watchlist/add/", views.watchlist_add, name="watchlist-add"),
    path("watchlist/<slug:slug>/", views.watchlist_remove, name="watchlist-remove"),
    path("profile/", views.profile_update, name="profile-update"),
    path("billing/plans/", views.billing_plans, name="billing-plans"),
    path("billing/me/", views.billing_me, name="billing-me"),
    path("billing/checkout/", views.billing_checkout, name="billing-checkout"),
    path("billing/verify/", views.billing_verify, name="billing-verify"),
    path("billing/ipn/", views.billing_ipn, name="billing-ipn"),
]
