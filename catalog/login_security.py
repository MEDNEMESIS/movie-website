import hashlib
import math
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import LoginGuard


def _digest(value):
    return hashlib.sha256(str(value).strip().lower().encode("utf-8")).hexdigest()


def _limit(scope):
    if scope == LoginGuard.Scope.IP:
        return max(1, int(settings.LOGIN_IP_FAILURE_LIMIT))
    return max(1, int(settings.LOGIN_FAILURE_LIMIT))


def _cooldown(scope):
    minutes = settings.LOGIN_IP_LOCKOUT_MINUTES if scope == LoginGuard.Scope.IP else settings.LOGIN_LOCKOUT_MINUTES
    return timedelta(minutes=max(1, int(minutes)))


def _state(guard, now, newly_locked=False):
    retry_after = 0
    if guard.locked_until:
        retry_after = max(0, math.ceil((guard.locked_until - now).total_seconds()))
    return {
        "locked": retry_after > 0,
        "newly_locked": newly_locked,
        "scope": guard.scope,
        "failures": guard.failures,
        "limit": _limit(guard.scope),
        "remaining": max(0, _limit(guard.scope) - guard.failures),
        "retry_after": retry_after,
        "locked_until": guard.locked_until,
    }


def _account_key(identifier, user=None):
    return _digest(f"user:{user.pk}" if user else f"identifier:{identifier}")


def _find_guard(scope, value):
    return LoginGuard.objects.filter(scope=scope, key=value).first()


def check(identifier, ip_address, user=None):
    now = timezone.now()
    for scope, value in (
        (LoginGuard.Scope.ACCOUNT, _account_key(identifier, user)),
        (LoginGuard.Scope.IP, _digest(ip_address)),
    ):
        guard = _find_guard(scope, value)
        if guard and guard.locked_until and guard.locked_until > now:
            return _state(guard, now)
    return None


def _apply_failure(guard, now):
    if guard.locked_until and guard.locked_until > now:
        return _state(guard, now)
    if guard.locked_until:
        guard.failures = 0
        guard.locked_until = None
    guard.failures += 1
    newly_locked = False
    if guard.failures >= _limit(guard.scope):
        guard.locked_until = now + _cooldown(guard.scope)
        newly_locked = True
    guard.save(update_fields=["failures", "locked_until", "updated_at", "user"])
    return _state(guard, now, newly_locked=newly_locked)


def record_failure(identifier, ip_address, user=None):
    now = timezone.now()
    with transaction.atomic():
        account, _ = LoginGuard.objects.select_for_update().get_or_create(
            scope=LoginGuard.Scope.ACCOUNT,
            key=_account_key(identifier, user),
            defaults={"user": user},
        )
        if user and account.user_id is None:
            account.user = user
        network, _ = LoginGuard.objects.select_for_update().get_or_create(
            scope=LoginGuard.Scope.IP,
            key=_digest(ip_address),
        )
        account_state = _apply_failure(account, now)
        network_state = _apply_failure(network, now)
    if account_state["locked"]:
        return account_state
    if network_state["locked"]:
        return network_state
    return account_state


def record_success(identifier, ip_address, user=None):
    now = timezone.now()
    LoginGuard.objects.filter(
        scope=LoginGuard.Scope.ACCOUNT,
        key=_account_key(identifier, user),
    ).update(failures=0, locked_until=None, updated_at=now)
    LoginGuard.objects.filter(
        scope=LoginGuard.Scope.IP,
        key=_digest(ip_address),
    ).update(failures=0, locked_until=None, updated_at=now)
