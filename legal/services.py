import ipaddress
import json
import uuid
from urllib.parse import unquote

from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from .models import (
    AccountDeletionConfirmation,
    AgreementAcceptance,
    AgreementType,
    LegalDocument,
    RightsRequest,
    UserLegalPreference,
)

COOKIE_NAME = "fena_cookie_consent"
COOKIE_MAX_AGE = 60 * 60 * 24 * 180
LEGAL_CATEGORIES = {
    "account": {"label": "Account & safety", "icon": "user-shield"},
    "privacy": {"label": "Privacy & data", "icon": "lock"},
    "payments": {"label": "Plans & payments", "icon": "credit-card"},
    "content": {"label": "Content & rights", "icon": "clapperboard"},
    "service": {"label": "Service rules", "icon": "circle-info"},
}
DOCUMENT_CATEGORIES = {
    "terms": "account",
    "acceptable-use": "account",
    "age-policy": "account",
    "parental-guidance": "account",
    "account-sharing": "account",
    "privacy": "privacy",
    "cookies": "privacy",
    "subscriptions": "payments",
    "refunds": "payments",
    "copyright": "content",
    "content-removal": "content",
    "service-availability": "service",
}


class LegalConsentError(ValueError):
    pass


def client_ip(request):
    if request is None:
        return None
    value = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
    value = value or request.META.get("REMOTE_ADDR", "")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def current_documents(scope=None):
    documents = LegalDocument.objects.filter(
        is_published=True, document_type__is_active=True
    ).select_related("document_type")
    if scope == "registration":
        documents = documents.filter(document_type__registration_required=True)
    elif scope == "checkout":
        documents = documents.filter(
            Q(document_type__registration_required=True) | Q(document_type__checkout_required=True)
        )
    latest_ids = (
        documents.order_by("document_type_id", "-published_at", "-pk")
        .values("document_type_id")
        .annotate(latest_id=models.Max("pk"))
        .values("latest_id")
    )
    return documents.filter(pk__in=latest_ids)


def get_document(code):
    return (
        current_documents()
        .filter(document_type__code=code)
        .first()
    )


def document_payload(document, accepted=False):
    category_key = DOCUMENT_CATEGORIES.get(document.document_type.code, "service")
    category = LEGAL_CATEGORIES[category_key]
    return {
        "code": document.document_type.code,
        "name": document.document_type.name,
        "category": category_key,
        "category_label": category["label"],
        "category_icon": category["icon"],
        "title": document.title,
        "version": document.version,
        "summary": document.summary,
        "published_at": document.published_at.isoformat() if document.published_at else None,
        "url": f"/legal/{document.document_type.code}/",
        "accepted": accepted,
    }


def accepted_document_ids(user):
    if not user or not user.is_authenticated:
        return set()
    return set(
        AgreementAcceptance.objects.filter(user=user, status=AgreementAcceptance.Status.ACCEPTED).values_list(
            "document_id", flat=True
        )
    )


def pending_documents(user, scope=None):
    accepted_ids = accepted_document_ids(user)
    return [document for document in current_documents(scope) if document.pk not in accepted_ids]


def registration_documents():
    return list(current_documents("registration"))


def checkout_documents():
    return list(current_documents("checkout"))


def preferences_payload(request, user=None):
    if user and user.is_authenticated:
        preference = UserLegalPreference.objects.filter(user=user).first()
        if preference:
            return {
                "analytics": preference.analytics_cookies,
                "marketing": preference.marketing_cookies,
                "marketing_emails": preference.marketing_emails,
                "cookie_policy_version": preference.cookie_policy_version,
                "recorded_at": preference.cookie_choice_recorded_at.isoformat() if preference.cookie_choice_recorded_at else None,
            }
        return {"analytics": False, "marketing": False, "marketing_emails": False, "cookie_policy_version": "", "recorded_at": None}
    try:
        saved = json.loads(unquote(request.COOKIES.get(COOKIE_NAME, "{}")))
    except (TypeError, json.JSONDecodeError):
        saved = {}
    return {
        "analytics": saved.get("analytics") is True,
        "marketing": saved.get("marketing") is True,
        "marketing_emails": False,
        "cookie_policy_version": saved.get("version", "") if isinstance(saved.get("version", ""), str) else "",
        "recorded_at": None,
    }


def legal_payload(user):
    pending = [document_payload(document) for document in pending_documents(user, "registration")]
    return {
        "pending_required": pending,
        "pending_checkout": [document_payload(document) for document in pending_documents(user, "checkout")],
        "acceptance_count": AgreementAcceptance.objects.filter(
            user=user, status=AgreementAcceptance.Status.ACCEPTED
        ).count(),
        "preferences": preferences_payload(None, user),
    }


def validate_acceptance(accepted, documents, age_confirmed=False):
    if not isinstance(accepted, dict):
        raise LegalConsentError("Acceptance details are missing. Review the agreements and try again.")
    age_document = next((document for document in documents if document.document_type.code == "age-policy"), None)
    if age_document and age_confirmed is not True:
        raise LegalConsentError("You must confirm that you are at least 18 years old.")
    for document in documents:
        code = document.document_type.code
        if accepted.get(code) != document.version:
            raise LegalConsentError(f"Accept the current version of {document.document_type.name} (v{document.version}).")


def record_acceptances(
    user,
    accepted,
    request=None,
    scope="registration",
    source=AgreementAcceptance.Source.REGISTRATION,
    age_confirmed=False,
    marketing_emails=None,
):
    documents = list(current_documents(scope))
    validate_acceptance(accepted, documents, age_confirmed=age_confirmed)
    now = timezone.now()
    ip_address = client_ip(request)
    user_agent = (request.META.get("HTTP_USER_AGENT", "")[:255] if request is not None else "")
    with transaction.atomic():
        for document in documents:
            acceptance, _ = AgreementAcceptance.objects.get_or_create(
                user=user,
                document=document,
                defaults={
                    "accepted_version": document.version,
                    "accepted_title": document.title,
                    "content_hash": document.content_hash,
                },
            )
            acceptance.accepted_version = document.version
            acceptance.accepted_title = document.title
            acceptance.content_hash = document.content_hash
            acceptance.accepted_at = now
            acceptance.status = AgreementAcceptance.Status.ACCEPTED
            acceptance.source = source
            acceptance.ip_address = ip_address
            acceptance.user_agent = user_agent
            acceptance.revoked_at = None
            acceptance.save(
                update_fields=[
                    "accepted_version",
                    "accepted_title",
                    "content_hash",
                    "accepted_at",
                    "status",
                    "source",
                    "ip_address",
                    "user_agent",
                    "revoked_at",
                ]
            )
        if marketing_emails is not None:
            set_marketing_emails(user, marketing_emails is True)
    return documents


def form_acceptance(post_data):
    accepted = {}
    for key, value in post_data.items():
        if key.startswith("agreement_"):
            accepted[key.removeprefix("agreement_")] = value
    return accepted


def set_marketing_emails(user, enabled):
    preference, _ = UserLegalPreference.objects.get_or_create(user=user)
    preference.marketing_emails = enabled is True
    preference.save(update_fields=["marketing_emails", "updated_at"])
    return preference.marketing_emails


def set_cookie_preferences(request, data):
    if not isinstance(data, dict):
        raise ValueError("Cookie preferences must be an object.")
    analytics = data.get("analytics") is True
    marketing = data.get("marketing") is True
    cookie_document = get_document("cookies")
    version = cookie_document.version if cookie_document else ""
    if request.user.is_authenticated:
        preference, _ = UserLegalPreference.objects.get_or_create(user=request.user)
        preference.analytics_cookies = analytics
        preference.marketing_cookies = marketing
        preference.cookie_policy_version = version
        preference.cookie_choice_recorded_at = timezone.now()
        preference.save(
            update_fields=[
                "analytics_cookies",
                "marketing_cookies",
                "cookie_policy_version",
                "cookie_choice_recorded_at",
                "updated_at",
            ]
        )
    return {
        "analytics": analytics,
        "marketing": marketing,
        "version": version,
    }


def safe_next_url(value, fallback="/legal/agreements/"):
    if value and url_has_allowed_host_and_scheme(
        value,
        allowed_hosts=None,
        require_https=False,
    ) and value.startswith("/") and not value.startswith("//"):
        return value
    return fallback


def publish_document(document):
    if document.is_published:
        return document
    document.is_published = True
    if not document.published_at:
        document.published_at = timezone.now()
    document.full_clean()
    document.save(update_fields=["is_published", "published_at", "updated_at"])
    return document


def delete_account(user, request=None):
    from django.contrib.auth.models import User

    now = timezone.now()
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)
        session_keys = list(locked.devices.values_list("session_key", flat=True))
        from django.contrib.sessions.models import Session

        from catalog.models import RememberToken, UserDevice

        AccountDeletionConfirmation.objects.update_or_create(
            user=locked,
            defaults={
                "confirmed_at": now,
                "completed_at": now,
                "ip_address": client_ip(request),
                "user_agent": request.META.get("HTTP_USER_AGENT", "")[:255] if request else "",
            },
        )
        locked.is_active = False
        locked.first_name = ""
        locked.last_name = ""
        locked.email = ""
        locked.username = f"deleted-{uuid.uuid4().hex}@invalid.invalid"
        locked.set_unusable_password()
        locked.save(update_fields=["is_active", "first_name", "last_name", "email", "username", "password"])
        Session.objects.filter(session_key__in=session_keys).delete()
        UserDevice.objects.filter(user=locked).delete()
        RememberToken.objects.filter(user=locked).delete()
        UserLegalPreference.objects.filter(user=locked).update(
            analytics_cookies=False,
            marketing_cookies=False,
            marketing_emails=False,
            updated_at=now,
        )
        RightsRequest.objects.filter(user=locked).update(
            user=None,
            name="Deleted user",
            email=f"deleted-{uuid.uuid4().hex}@invalid.invalid",
        )
    return locked
