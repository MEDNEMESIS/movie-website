from django.conf import settings
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.utils import timezone


@receiver(user_logged_in)
def stamp_login(request, user, **kwargs):
    if request is None or not hasattr(request, "session"):
        return
    remembered = getattr(request, "fena_remember_login", False)
    if request.path.startswith("/admin/login/"):
        remembered = request.POST.get("remember_me") in {"1", "on", "true"}
    request.session.pop("admin_reauth_remember", None)
    request.session.set_expiry(settings.SESSION_REMEMBER_DAYS * 86400 if remembered else 0)
    request.session["fena_remember"] = remembered
    request.session["fena_password_at"] = timezone.now().timestamp()
