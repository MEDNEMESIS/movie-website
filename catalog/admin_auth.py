"""Password reset for the admin login page.

The site has its own JSON reset flow; this adds the same recovery path to
/admin/ and only emails staff accounts, so a viewer's address can never be used
to reset an admin password. Links use Django's single-use, expiring tokens and
the admin templates are branded through Jazzmin.
"""

import logging

from django.conf import settings
from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.views import (
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.urls import reverse, reverse_lazy

logger = logging.getLogger(__name__)


def _timeout_minutes():
    return max(1, settings.PASSWORD_RESET_TIMEOUT // 60)


class AdminPasswordResetForm(PasswordResetForm):
    def get_users(self, email):
        return (user for user in super().get_users(email) if user.is_staff)

    def send_mail(
        self,
        subject_template_name,
        email_template_name,
        context,
        from_email,
        to_email,
        html_email_template_name=None,
    ):
        try:
            super().send_mail(
                subject_template_name,
                email_template_name,
                context,
                from_email,
                to_email,
                html_email_template_name=html_email_template_name,
            )
        except Exception:
            # SMTP hiccups must not turn into a 500 that reveals the address
            # belongs to a staff account.
            logger.exception("Admin password reset email failed for %s", to_email)


class AdminPasswordResetView(PasswordResetView):
    form_class = AdminPasswordResetForm
    success_url = reverse_lazy("admin_password_reset_done")

    def form_valid(self, form):
        self.extra_email_context = {
            "site_name": "Fena Tulabe",
            "site_url": settings.SITE_URL,
            "timeout_minutes": _timeout_minutes(),
        }
        return super().form_valid(form)


class AdminPasswordResetDoneView(PasswordResetDoneView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["timeout_minutes"] = _timeout_minutes()
        return context


class AdminPasswordResetConfirmView(PasswordResetConfirmView):
    def get_success_url(self):
        return reverse("admin:login") + "?reset=1"
