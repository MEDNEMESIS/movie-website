import hashlib
import json
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from catalog.middleware import requires_reauthentication

from .forms import (
    AccountDeletionForm,
    CopyrightComplaintForm,
    RegistrationConsentForm,
    RightsRequestForm,
)
from .models import AgreementAcceptance
from .services import (
    COOKIE_MAX_AGE,
    COOKIE_NAME,
    LegalConsentError,
    accepted_document_ids,
    client_ip,
    current_documents,
    delete_account,
    document_payload,
    form_acceptance,
    get_document,
    legal_payload,
    pending_documents,
    preferences_payload,
    record_acceptances,
    registration_documents,
    safe_next_url,
    set_cookie_preferences,
)


def _json_body(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _throttled(scope, request, limit=5, window=3600):
    digest = hashlib.sha256(str(client_ip(request) or "unknown").encode()).hexdigest()[:24]
    key = f"fena:legal-rate:{scope}:{digest}"
    now = timezone.now().timestamp()
    stamps = [stamp for stamp in cache.get(key, []) if now - stamp < window]
    if len(stamps) >= limit:
        return True
    stamps.append(now)
    cache.set(key, stamps, window)
    return False


def agreement_list(request):
    accepted_ids = accepted_document_ids(request.user)
    documents = current_documents()
    return render(
        request,
        "legal/index.html",
        {
            "documents": [document_payload(document, document.pk in accepted_ids) for document in documents],
            "page": "legal",
        },
    )


def agreement_detail(request, code):
    document = get_document(code)
    if document is None:
        raise Http404("Agreement not found.")
    accepted_ids = accepted_document_ids(request.user)
    category = document_payload(document)
    return render(
        request,
        "legal/document.html",
        {
            "document": document,
            "accepted": document.pk in accepted_ids,
            "category": category,
            "reading_minutes": max(1, (len(document.content.split()) + 219) // 220),
            "page": "legal-document",
        },
    )


@login_required
def agreement_acceptance(request):
    pending = pending_documents(request.user, "registration")
    next_url = safe_next_url(request.POST.get("next") or request.GET.get("next"))
    if request.method == "POST":
        try:
            record_acceptances(
                request.user,
                form_acceptance(request.POST),
                request=request,
                scope="registration",
                source=AgreementAcceptance.Source.LOGIN,
                age_confirmed="agreement_age-policy" in request.POST,
            )
        except LegalConsentError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Your agreement acceptances have been recorded.")
            return redirect(next_url)
    pending = pending_documents(request.user, "registration")
    history = request.user.legal_acceptances.select_related("document__document_type")
    return render(
        request,
        "legal/agreements.html",
        {
            "pending": pending,
            "documents": current_documents(),
            "history": history,
            "next_url": next_url,
            "page": "legal-agreements",
        },
    )


@login_required
@require_POST
def accept_api(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON."}, status=400)
    scope = data.get("scope", "checkout")
    if not isinstance(scope, str) or scope not in {"registration", "checkout"}:
        return JsonResponse({"error": "Unknown acceptance context."}, status=400)
    try:
        documents = record_acceptances(
            request.user,
            data.get("agreements"),
            request=request,
            scope=scope,
            source=AgreementAcceptance.Source.CHECKOUT if scope == "checkout" else AgreementAcceptance.Source.LOGIN,
            age_confirmed=data.get("age_confirmed") is True,
        )
    except LegalConsentError as exc:
        return JsonResponse({"error": str(exc), "legal": legal_payload(request.user)}, status=400)
    return JsonResponse(
        {
            "ok": True,
            "accepted": [document_payload(document) for document in documents],
            "legal": legal_payload(request.user),
        }
    )


def cookie_preferences(request):
    if request.method == "GET":
        return JsonResponse(preferences_payload(request, request.user))
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON."}, status=400)
    try:
        preferences = set_cookie_preferences(request, data)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    response = JsonResponse({"ok": True, "preferences": preferences_payload(request, request.user)})
    response.set_cookie(
        COOKIE_NAME,
        quote(json.dumps(preferences, separators=(",", ":")), safe=""),
        max_age=COOKIE_MAX_AGE,
        samesite="Lax",
        secure=request.is_secure(),
        httponly=False,
    )
    return response


@login_required
@require_POST
def account_deletion(request):
    if requires_reauthentication(request.session):
        return JsonResponse({"error": "Confirm your password to continue.", "reauth": True}, status=403)
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON."}, status=400)
    form = AccountDeletionForm(data)
    if not form.is_valid():
        return JsonResponse({"error": next(iter(form.errors.values()))[0]}, status=400)
    delete_account(request.user, request)
    logout(request)
    response = JsonResponse({"ok": True, "message": "Your account has been deleted."})
    response.delete_cookie("remember_me")
    response.delete_cookie(COOKIE_NAME)
    return response


def google_consent(request):
    pending = request.session.get("google_pending_signup")
    documents = registration_documents()
    if request.method == "POST":
        form = RegistrationConsentForm(request.POST, documents=documents)
        if form.is_valid() and pending:
            from catalog.views import complete_google_signup

            accepted = {
                document.document_type.code: document.version
                for document in documents
                if form.cleaned_data.get(document.document_type.code)
            }
            request.session["google_registration_acceptance"] = {
                "agreements": accepted,
                "age_confirmed": form.cleaned_data.get("age-policy") is True,
                "marketing_emails": form.cleaned_data.get("marketing_emails") is True,
            }
            return complete_google_signup(request)
        if not pending:
            form.add_error(None, "This Google sign-up session expired. Start again from the sign-up page.")
    else:
        form = RegistrationConsentForm(documents=documents)
    return render(
        request,
        "legal/google-consent.html",
        {
            "form": form,
            "documents": documents,
            "pending": pending,
            "page": "legal-google-consent",
        },
    )


def copyright_complaint(request):
    form = CopyrightComplaintForm(request.POST or None)
    if request.method == "POST":
        if _throttled("copyright", request):
            form.add_error(None, "Too many submissions. Please wait before trying again.")
        elif form.is_valid():
            complaint = form.save(commit=False)
            complaint.ip_address = client_ip(request)
            complaint.user_agent = request.META.get("HTTP_USER_AGENT", "")[:255]
            complaint.save()
            return redirect("/legal/copyright-complaint/?sent=1#copyright-complaint")
    return render(
        request,
        "legal/copyright-complaint.html",
        {"form": form, "sent": request.GET.get("sent") == "1", "page": "legal-complaint"},
    )


def rights_request(request):
    form = RightsRequestForm(request.POST or None)
    if request.method == "POST":
        if _throttled("rights", request, limit=10):
            form.add_error(None, "Too many submissions. Please wait before trying again.")
        elif form.is_valid():
            rights = form.save(commit=False)
            rights.user = request.user if request.user.is_authenticated else None
            rights.ip_address = client_ip(request)
            rights.user_agent = request.META.get("HTTP_USER_AGENT", "")[:255]
            rights.save()
            return redirect("/legal/request/?sent=1#rights-request")
    return render(
        request,
        "legal/rights-request.html",
        {"form": form, "sent": request.GET.get("sent") == "1", "page": "legal-request"},
    )
