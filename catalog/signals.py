from django.contrib.auth.models import User
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from .models import RememberToken
from .remember import scope_for_request


@receiver(user_logged_in)
def stamp_login(request, user, **kwargs):
    """Mark how the session was authenticated and queue a remember cookie."""
    if request is None:
        return
    session = getattr(request, "session", None)
    if session is None:
        return
    # Both flows use a browser-session cookie. Persistent sign-in is carried by
    # the separate remember cookie, never by a long-lived session cookie.
    session.set_expiry(0)
    if not getattr(request, "fena_auto_login", False):
        session["fena_auth_level"] = "password"
        session["fena_password_at"] = timezone.now().timestamp()
    else:
        session["fena_auth_level"] = "remember"
        session["fena_password_at"] = None

    wanted = getattr(request, "fena_remember_login", False)
    if not wanted and request.path.startswith("/admin/login/"):
        wanted = (request.POST.get("remember_me") or "").lower() in {"1", "on", "true", "yes"}
    if wanted and user.is_active:
        request.fena_issue_remember = True
        request.fena_issue_scope = scope_for_request(request)


@receiver(user_logged_out)
def forget_remember_cookie(request, user, **kwargs):
    if request is None or getattr(request, "fena_keep_remember", False):
        return
    request.fena_clear_remember = True
    request.fena_clear_scope = scope_for_request(request)


@receiver(pre_save, sender=User)
def capture_old_password(sender, instance, **kwargs):
    if instance.pk:
        instance._fena_old_password = (
            sender.objects.filter(pk=instance.pk).values_list("password", flat=True).first()
        )


@receiver(post_save, sender=User)
def revoke_remember_on_password_change(sender, instance, created, **kwargs):
    if created:
        return
    old = getattr(instance, "_fena_old_password", None)
    if old and old != instance.password:
        RememberToken.objects.filter(user=instance).delete()
