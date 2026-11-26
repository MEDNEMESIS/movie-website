import json
import time
from datetime import timedelta
from unittest import mock
from urllib.parse import unquote

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from catalog.models import RememberToken, UserDevice
from legal import services
from legal.admin import CopyrightComplaintAdmin, LegalDocumentAdmin
from legal.models import (
    AccountDeletionConfirmation,
    AgreementAcceptance,
    AgreementType,
    CopyrightComplaint,
    LegalDocument,
    RightsRequest,
    UserLegalPreference,
)


def post_json(client, url, payload):
    return client.post(url, data=json.dumps(payload), content_type="application/json")


def acceptance_payload(scope="registration", marketing_emails=False):
    documents = services.registration_documents() if scope == "registration" else services.checkout_documents()
    return {
        "agreements": {document.document_type.code: document.version for document in documents},
        "age_confirmed": True,
        "marketing_emails": marketing_emails,
    }


def make_user(email="member@example.com", accept=True):
    user = User.objects.create_user(username=email, email=email, password="pw123456", first_name="Member")
    if accept:
        services.record_acceptances(
            user,
            acceptance_payload()["agreements"],
            scope="registration",
            age_confirmed=True,
        )
    return user


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "legal-tests"}},
    EMAIL_DNS_CHECK=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    TRIAL_DAYS=7,
)
class LegalTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()

    def test_all_twelve_agreements_are_seeded(self):
        self.assertEqual(AgreementType.objects.count(), 12)
        self.assertEqual(LegalDocument.objects.filter(is_published=True, version="1.0").count(), 12)
        self.assertEqual(
            {document.document_type.code for document in services.registration_documents()},
            {"terms", "privacy", "age-policy"},
        )
        self.assertEqual(
            {document.document_type.code for document in services.checkout_documents()},
            {"terms", "privacy", "age-policy", "subscriptions", "refunds"},
        )

    def test_acceptance_requires_exact_versions_and_age_confirmation(self):
        documents = services.registration_documents()
        payload = acceptance_payload()
        services.validate_acceptance(payload["agreements"], documents, age_confirmed=True)
        with self.assertRaises(services.LegalConsentError):
            services.validate_acceptance(payload["agreements"], documents, age_confirmed=False)
        payload["agreements"]["terms"] = "outdated"
        with self.assertRaisesRegex(services.LegalConsentError, "current version"):
            services.validate_acceptance(payload["agreements"], documents, age_confirmed=True)
        with self.assertRaisesRegex(services.LegalConsentError, "missing"):
            services.validate_acceptance(None, documents, age_confirmed=True)

    def test_record_acceptances_stores_version_hash_and_evidence(self):
        user = make_user(accept=False)
        request = self.factory.post(
            "/legal/agreements/",
            HTTP_X_FORWARDED_FOR="203.0.113.9, 10.0.0.1",
            HTTP_USER_AGENT="Legal test browser",
        )
        services.record_acceptances(
            user,
            acceptance_payload()["agreements"],
            request=request,
            scope="registration",
            age_confirmed=True,
            marketing_emails=True,
        )
        acceptance = AgreementAcceptance.objects.get(user=user, document__document_type__code="terms")
        self.assertEqual(acceptance.accepted_version, "1.0")
        self.assertEqual(acceptance.content_hash, acceptance.document.content_hash)
        self.assertEqual(acceptance.ip_address, "203.0.113.9")
        self.assertEqual(acceptance.user_agent, "Legal test browser")
        self.assertTrue(user.legal_preferences.marketing_emails)
        services.record_acceptances(user, acceptance_payload()["agreements"], age_confirmed=True)
        self.assertEqual(user.legal_acceptances.count(), 3)

    def test_revised_version_is_the_only_pending_document(self):
        user = make_user()
        current = services.get_document("terms")
        LegalDocument.objects.create(
            document_type=current.document_type,
            version="1.1",
            title="Updated Terms",
            summary="Revised terms",
            content="## Updated terms\nA revised agreement.",
            is_published=True,
            published_at=timezone.now() + timedelta(minutes=1),
        )
        pending = services.pending_documents(user, "registration")
        self.assertEqual([document.version for document in pending], ["1.1"])
        self.assertEqual(len(services.registration_documents()), 3)
        self.assertFalse(user.legal_acceptances.filter(document=current, status="revoked").exists())

    def test_revised_acceptance_preserves_version_history(self):
        user = make_user()
        current = services.get_document("terms")
        LegalDocument.objects.create(
            document_type=current.document_type,
            version="1.1",
            title="Updated Terms",
            summary="Revised terms",
            content="## Updated terms\nA revised agreement.",
            is_published=True,
            published_at=timezone.now() + timedelta(minutes=1),
        )
        services.record_acceptances(user, acceptance_payload()["agreements"], age_confirmed=True)
        history = user.legal_acceptances.filter(document__document_type=current.document_type)
        self.assertEqual(history.count(), 2)
        self.assertEqual(set(history.values_list("accepted_version", flat=True)), {"1.0", "1.1"})
        self.assertFalse(services.pending_documents(user, "registration"))

    def test_published_documents_are_immutable_and_admin_can_publish_drafts(self):
        published = services.get_document("privacy")
        published.content += "\nChanged after publication."
        with self.assertRaises(ValidationError):
            published.save()
        draft = LegalDocument.objects.create(
            document_type=published.document_type,
            version="1.1",
            title="Privacy Policy",
            summary="Draft",
            content="## Privacy\nDraft content.",
        )
        model_admin = LegalDocumentAdmin(LegalDocument, mock.Mock())
        model_admin.message_user = mock.Mock()
        request = mock.Mock()
        model_admin.publish_selected(request, LegalDocument.objects.filter(pk=draft.pk))
        draft.refresh_from_db()
        self.assertTrue(draft.is_published)
        self.assertIsNotNone(draft.published_at)
        model_admin.message_user.assert_called_once()

    def test_updated_agreement_page_records_exact_acceptance_and_redirects(self):
        user = make_user(accept=False)
        self.client.force_login(user)
        response = self.client.post(
            "/legal/agreements/",
            {
                "agreement_terms": "1.0",
                "agreement_privacy": "1.0",
                "agreement_age-policy": "1.0",
                "next": "/profile.html",
            },
        )
        self.assertRedirects(response, "/profile.html", fetch_redirect_response=False)
        self.assertEqual(user.legal_acceptances.count(), 3)
        self.assertFalse(services.pending_documents(user, "registration"))

    def test_stale_agreement_post_is_rejected(self):
        user = make_user(accept=False)
        self.client.force_login(user)
        response = self.client.post(
            "/legal/agreements/",
            {"agreement_terms": "0.9", "agreement_privacy": "1.0", "agreement_age-policy": "1.0"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(user.legal_acceptances.count(), 0)

    def test_accept_api_rejects_missing_checkout_consent(self):
        user = make_user()
        self.client.force_login(user)
        response = post_json(self.client, "/api/legal/accept/", {"scope": "checkout", "agreements": {}})
        self.assertEqual(response.status_code, 400)
        self.assertIn("legal", response.json())

    def test_signup_page_has_consent_without_payment_prompt(self):
        response = self.client.get("/signup.html")
        self.assertContains(response, 'id="signup_terms"')
        self.assertContains(response, 'id="signupMarketing"')
        self.assertNotContains(response, "Pesapal")
        self.assertNotContains(response, "checkoutLegalData")

    def test_signup_requires_legal_consent_before_sending_code(self):
        response = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "New Viewer", "email": "new@example.com", "password": "pw123456"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("missing", response.json()["error"].lower())
        self.assertFalse(User.objects.filter(email="new@example.com").exists())
        accepted = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "New Viewer", "email": "new@example.com", "password": "pw123456", **acceptance_payload()},
        )
        self.assertEqual(accepted.status_code, 202)

    def test_guest_cookie_choices_default_off_and_persist(self):
        initial = self.client.get("/api/legal/cookies/").json()
        self.assertFalse(initial["analytics"])
        self.assertFalse(initial["marketing"])
        response = post_json(self.client, "/api/legal/cookies/", {"analytics": True, "marketing": False})
        self.assertEqual(response.status_code, 200)
        self.assertIn(services.COOKIE_NAME, response.cookies)
        cookie_value = response.cookies[services.COOKIE_NAME].value
        self.assertNotIn('"', cookie_value)
        self.assertEqual(
            json.loads(unquote(cookie_value)),
            {"analytics": True, "marketing": False, "version": "1.0"},
        )
        saved = self.client.get("/api/legal/cookies/").json()
        self.assertTrue(saved["analytics"])
        self.assertFalse(saved["marketing"])
        self.assertEqual(saved["cookie_policy_version"], "1.0")

    def test_cookie_and_marketing_preferences_are_separate_for_members(self):
        user = make_user()
        self.client.force_login(user)
        post_json(self.client, "/api/legal/cookies/", {"analytics": True, "marketing": True})
        preference = UserLegalPreference.objects.get(user=user)
        self.assertTrue(preference.analytics_cookies)
        self.assertTrue(preference.marketing_cookies)
        self.assertFalse(preference.marketing_emails)
        services.set_marketing_emails(user, True)
        post_json(self.client, "/api/legal/cookies/", {"analytics": False, "marketing": False})
        preference.refresh_from_db()
        self.assertTrue(preference.marketing_emails)
        self.assertFalse(preference.analytics_cookies)
        self.assertFalse(preference.marketing_cookies)

    def test_copyright_complaint_requires_declarations_and_rejects_honeypot(self):
        payload = {
            "complainant_name": "Rights Owner",
            "complainant_email": "rights@example.com",
            "role": CopyrightComplaint.Role.OWNER,
            "affected_work": "Example Film",
            "content_url": "https://example.com/watch/example-film",
            "rights_details": "I own the copyright and licence.",
            "good_faith": True,
            "accurate": True,
            "authorized": True,
            "signature": "Rights Owner",
        }
        response = self.client.post("/legal/copyright-complaint/", payload)
        self.assertRedirects(response, "/legal/copyright-complaint/?sent=1#copyright-complaint", fetch_redirect_response=False)
        self.assertEqual(CopyrightComplaint.objects.count(), 1)
        payload["website"] = "spam.example"
        response = self.client.post("/legal/copyright-complaint/", payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(CopyrightComplaint.objects.count(), 1)

    def test_copyright_admin_can_link_complaint_to_movie(self):
        model_admin = CopyrightComplaintAdmin(CopyrightComplaint, mock.Mock())
        self.assertNotIn("movie", model_admin.get_readonly_fields(mock.Mock()))

    def test_rights_and_refund_request_is_saved_and_linked_to_member(self):
        user = make_user()
        self.client.force_login(user)
        response = self.client.post(
            "/legal/request/",
            {
                "name": "Member",
                "email": user.email,
                "kind": RightsRequest.Kind.REFUND,
                "payment_reference": "order-123",
                "details": "Please review this payment.",
            },
        )
        self.assertRedirects(response, "/legal/request/?sent=1#rights-request", fetch_redirect_response=False)
        request = RightsRequest.objects.get()
        self.assertEqual(request.user, user)
        self.assertEqual(request.payment_reference, "order-123")
        self.assertEqual(request.status, RightsRequest.Status.NEW)

    def test_account_deletion_requires_recent_password_confirmation(self):
        user = make_user()
        self.client.force_login(user)
        session = self.client.session
        session["fena_remember"] = True
        session["fena_password_at"] = time.time() - settings.SESSION_COOKIE_AGE - 1
        session.save()
        payload = {"confirmation": "DELETE", "acknowledge": True}
        blocked = post_json(self.client, "/api/legal/account/deletion/", payload)
        self.assertEqual(blocked.status_code, 403)
        self.assertTrue(blocked.json()["reauth"])
        self.assertTrue(User.objects.get(pk=user.pk).is_active)
        session = self.client.session
        session["fena_password_at"] = time.time()
        session.save()
        response = post_json(self.client, "/api/legal/account/deletion/", payload)
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertEqual(user.email, "")
        self.assertTrue(user.username.startswith("deleted-"))
        self.assertFalse(user.has_usable_password())
        self.assertTrue(AccountDeletionConfirmation.objects.filter(user=user, completed_at__isnull=False).exists())
        self.assertEqual(user.legal_acceptances.count(), 3)

    def test_delete_account_revokes_devices_and_anonymises_rights_requests(self):
        user = make_user()
        session_key = "legal-deletion-session"
        UserDevice.objects.create(user=user, session_key=session_key)
        RememberToken.objects.create(
            selector="legaldeletion",
            validator_hash="a" * 64,
            user=user,
            session_key=session_key,
            expires_at=timezone.now() + timedelta(days=1),
        )
        RightsRequest.objects.create(
            user=user,
            name="Member",
            email=user.email,
            kind=RightsRequest.Kind.ACCESS,
            details="My data",
        )
        UserLegalPreference.objects.create(user=user, analytics_cookies=True, marketing_emails=True)
        services.delete_account(user, self.factory.delete("/api/legal/account/deletion/"))
        self.assertFalse(UserDevice.objects.filter(user=user).exists())
        self.assertFalse(RememberToken.objects.filter(user=user).exists())
        request = RightsRequest.objects.get()
        self.assertIsNone(request.user)
        self.assertEqual(request.name, "Deleted user")
        self.assertTrue(request.email.endswith("@invalid.invalid"))
        preference = UserLegalPreference.objects.get(user=user)
        self.assertFalse(preference.analytics_cookies)
        self.assertFalse(preference.marketing_emails)

    def test_google_signup_requires_consent_before_creating_account(self):
        session = self.client.session
        session["google_pending_signup"] = {
            "email": "google@example.com",
            "name": "Google Viewer",
            "ref": "",
            "remember": False,
            "next": "/",
        }
        session.save()
        response = self.client.post("/legal/google-consent/", {"terms": "on"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(email="google@example.com").exists())
        payload = {
            document.document_type.code: "on"
            for document in services.registration_documents()
        }
        payload["marketing_emails"] = "on"
        response = self.client.post("/legal/google-consent/", payload)
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        user = User.objects.get(email="google@example.com")
        self.assertEqual(user.legal_acceptances.count(), 3)
        self.assertTrue(user.legal_preferences.marketing_emails)

    def test_legal_document_escapes_administrator_html(self):
        current = services.get_document("terms")
        LegalDocument.objects.create(
            document_type=current.document_type,
            version="1.1",
            title="Escaping test",
            summary="Escaping test",
            content="<script>alert('unsafe')</script>\n## Safe heading",
            is_published=True,
            published_at=timezone.now() + timedelta(minutes=1),
        )
        response = self.client.get("/legal/terms/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<script>alert('unsafe')</script>")
        self.assertContains(response, "&lt;script&gt;alert")
        self.assertContains(response, "<h2>Safe heading</h2>")
