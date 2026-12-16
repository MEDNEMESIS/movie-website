import json
import re
import tempfile
from io import BytesIO
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from PIL import Image

from catalog import billing, pesapal
from legal import services as legal_services
from legal.models import AgreementAcceptance
from catalog.models import (
    AccountProfile,
    CastMember,
    Movie,
    MovieDownload,
    Payment,
    EmailVerification,
    LoginGuard,
    SignupChallenge,
    Plan,
    Referral,
    ReferralProfile,
    RememberToken,
    Subscription,
    UserDevice,
    VJ,
)

# Sandbox credentials so the client code takes its happy path; HTTP is always mocked.
SANDBOX = dict(
    PESAPAL_ENV="sandbox",
    PESAPAL_CONSUMER_KEY="ck_test",
    PESAPAL_CONSUMER_SECRET="cs_test",
    PESAPAL_IPN_ID="ipn_test",
)


class FakeResponse:
    """Minimal stand-in for requests.Response."""

    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = {} if payload is None else payload
        self.text = text if text is not None else json.dumps(self._payload)

    def json(self):
        return self._payload


def make_plan(code="monthly", name="Monthly", days=30, price="5.00", active=True, cycle="monthly", downloads=False, download_limit=0):
    return Plan.objects.create(
        name=name, code=code, cycle=cycle, duration_days=days,
        price_usd=Decimal(price), is_active=active,
        downloads_enabled=downloads, download_limit=download_limit,
    )


def registration_consent():
    return {
        "agreements": {
            document.document_type.code: document.version
            for document in legal_services.registration_documents()
        },
        "age_confirmed": True,
        "marketing_emails": False,
    }


def checkout_consent():
    return {
        "agreements": {
            document.document_type.code: document.version
            for document in legal_services.checkout_documents()
        },
        "age_confirmed": True,
    }


def make_user(email="buyer@example.com", password="pw123456", accept_legal=True, **kwargs):
    user = User.objects.create_user(username=email, email=email, password=password, **kwargs)
    if accept_legal:
        legal_services.record_acceptances(
            user,
            registration_consent()["agreements"],
            scope="registration",
            age_confirmed=True,
        )
    return user


def post_json(client, url, body):
    return client.post(url, data=json.dumps(body), content_type="application/json")


# --------------------------------------------------------------------------- #
# Pesapal HTTP client
# --------------------------------------------------------------------------- #
@override_settings(**SANDBOX)
class PesapalClientTests(TestCase):
    def setUp(self):
        cache.clear()

    def _post_router(self, submit=None, register=None, token="tok-abc"):
        def _post(url, json=None, headers=None, timeout=None, **kwargs):
            if url.endswith("/Auth/RequestToken"):
                return FakeResponse(200, {"token": token})
            if url.endswith("/Transactions/SubmitOrderRequest"):
                return submit
            if url.endswith("/URLSetup/RegisterIPN"):
                return register
            return FakeResponse(404, {})
        return _post

    def test_auth_headers_fetches_and_caches_token(self):
        with mock.patch("catalog.pesapal.requests.post") as post:
            post.side_effect = self._post_router()
            headers = pesapal._auth_headers()
            self.assertEqual(headers["Authorization"], "Bearer tok-abc")
            self.assertEqual(post.call_count, 1)
            # Second call is served from cache — no new HTTP request.
            pesapal._auth_headers()
            self.assertEqual(post.call_count, 1)

    def test_auth_headers_missing_keys_raises(self):
        with override_settings(PESAPAL_CONSUMER_KEY="", PESAPAL_CONSUMER_SECRET=""):
            with self.assertRaises(pesapal.PesapalError):
                pesapal._auth_headers()

    def test_auth_headers_http_error_raises(self):
        with mock.patch("catalog.pesapal.requests.post") as post:
            post.return_value = FakeResponse(401, {"error": "bad creds"}, text="bad creds")
            with self.assertRaises(pesapal.PesapalError) as ctx:
                pesapal._auth_headers()
        self.assertIn("401", str(ctx.exception))

    def test_auth_headers_no_token_raises(self):
        with mock.patch("catalog.pesapal.requests.post") as post:
            post.return_value = FakeResponse(200, {})
            with self.assertRaises(pesapal.PesapalError):
                pesapal._auth_headers()

    def test_submit_order_returns_redirect_and_sends_payload(self):
        user = make_user(first_name="Ada", last_name="Lovelace")
        plan = make_plan()
        payment = Payment.objects.create(
            user=user, plan=plan, amount=plan.price_usd, merchant_reference="mref-1"
        )
        submit = FakeResponse(200, {"redirect_url": "https://pay/redirect", "order_tracking_id": "otid-1"})
        with mock.patch("catalog.pesapal.requests.post") as post:
            post.side_effect = self._post_router(submit=submit)
            data = pesapal.submit_order(payment, user, "https://site/return", "https://site/cancel")

        self.assertEqual(data["redirect_url"], "https://pay/redirect")
        self.assertEqual(data["order_tracking_id"], "otid-1")
        # The SubmitOrderRequest call is the second post (after RequestToken).
        sent = post.call_args_list[-1].kwargs["json"]
        self.assertEqual(sent["merchant_reference"], "mref-1")
        self.assertEqual(sent["amount"], 5.0)
        self.assertEqual(sent["currency"], "USD")
        self.assertEqual(sent["notification_id"], "ipn_test")
        self.assertEqual(sent["email"], "buyer@example.com")
        self.assertEqual(sent["callback_url"], "https://site/return")

    def test_submit_order_missing_ipn_id_raises(self):
        user = make_user()
        payment = Payment.objects.create(user=user, plan=make_plan(), amount=Decimal("5.00"), merchant_reference="m")
        with override_settings(PESAPAL_IPN_ID=""):
            with self.assertRaises(pesapal.PesapalError):
                pesapal.submit_order(payment, user, "https://site/return", "https://site/cancel")

    def test_submit_order_rejected_raises(self):
        user = make_user()
        payment = Payment.objects.create(user=user, plan=make_plan(), amount=Decimal("5.00"), merchant_reference="m")
        rejected = FakeResponse(200, {"error": {"message": "invalid currency"}})
        with mock.patch("catalog.pesapal.requests.post") as post:
            post.side_effect = self._post_router(submit=rejected)
            with self.assertRaises(pesapal.PesapalError):
                pesapal.submit_order(payment, user, "https://site/return", "https://site/cancel")

    def test_transaction_status_returns_json(self):
        with mock.patch("catalog.pesapal.requests.post") as post, \
                mock.patch("catalog.pesapal.requests.get") as get:
            post.side_effect = self._post_router()
            get.return_value = FakeResponse(200, {"payment_status_code": 1})
            data = pesapal.transaction_status("otid-1")
        self.assertEqual(data["payment_status_code"], 1)
        self.assertEqual(get.call_args.kwargs["params"], {"orderTrackingId": "otid-1"})

    def test_transaction_status_http_error_raises(self):
        with mock.patch("catalog.pesapal.requests.post") as post, \
                mock.patch("catalog.pesapal.requests.get") as get:
            post.side_effect = self._post_router()
            get.return_value = FakeResponse(500, {}, text="boom")
            with self.assertRaises(pesapal.PesapalError):
                pesapal.transaction_status("otid-1")

    def test_register_ipn_returns_payload(self):
        with mock.patch("catalog.pesapal.requests.post") as post:
            post.side_effect = self._post_router(register=FakeResponse(200, {"ipn_id": "ipn-new"}))
            data = pesapal.register_ipn("https://site/api/billing/ipn/")
        self.assertEqual(data["ipn_id"], "ipn-new")

    def test_register_ipn_missing_id_raises(self):
        with mock.patch("catalog.pesapal.requests.post") as post:
            post.side_effect = self._post_router(register=FakeResponse(200, {}))
            with self.assertRaises(pesapal.PesapalError):
                pesapal.register_ipn("https://site/api/billing/ipn/")


# --------------------------------------------------------------------------- #
# Billing domain logic
# --------------------------------------------------------------------------- #
class TrialTests(TestCase):
    @override_settings(TRIAL_DAYS=7)
    def test_start_trial_creates_active_window(self):
        sub = billing.start_trial(make_user())
        self.assertIsNotNone(sub)
        self.assertEqual(sub.status, Subscription.Status.TRIALING)
        self.assertTrue(billing.has_access(sub.user))
        self.assertAlmostEqual(sub.expires_at.date(), (timezone.now() + timezone.timedelta(days=7)).date())

    @override_settings(TRIAL_DAYS=7)
    def test_start_trial_only_once_per_account(self):
        user = make_user()
        billing.start_trial(user)
        self.assertIsNone(billing.start_trial(user))
        self.assertEqual(user.subscriptions.count(), 1)

    @override_settings(TRIAL_DAYS=0)
    def test_trial_disabled_when_zero_days(self):
        self.assertIsNone(billing.start_trial(make_user()))

    @override_settings(TRIAL_DAYS=7)
    def test_trial_not_regranted_after_expiry(self):
        user = make_user()
        Subscription.objects.create(
            user=user, status=Subscription.Status.EXPIRED,
            started_at=timezone.now() - timezone.timedelta(days=10),
            expires_at=timezone.now() - timezone.timedelta(days=3),
        )
        self.assertIsNone(billing.start_trial(user))


class AccessTests(TestCase):
    def test_anonymous_has_no_access(self):
        from django.contrib.auth.models import AnonymousUser
        self.assertIsNone(billing.current_subscription(AnonymousUser()))
        self.assertFalse(billing.has_access(AnonymousUser()))

    def test_expired_subscription_grants_no_access(self):
        user = make_user()
        Subscription.objects.create(
            user=user, status=Subscription.Status.EXPIRED,
            started_at=timezone.now() - timezone.timedelta(days=5),
            expires_at=timezone.now() - timezone.timedelta(seconds=1),
        )
        self.assertFalse(billing.has_access(user))

    def test_access_payload_reports_plan_and_days_left(self):
        user = make_user()
        plan = make_plan(name="Yearly")
        Subscription.objects.create(
            user=user, plan=plan, status=Subscription.Status.ACTIVE,
            started_at=timezone.now(), expires_at=timezone.now() + timezone.timedelta(days=30),
        )
        payload = billing.access_payload(user)
        self.assertTrue(payload["access"])
        self.assertEqual(payload["plan"], "Yearly")
        self.assertEqual(payload["days_left"], 30)

    def test_access_payload_none_when_no_subscription(self):
        payload = billing.access_payload(make_user())
        self.assertFalse(payload["access"])
        self.assertEqual(payload["status"], "none")
        self.assertEqual(payload["days_left"], 0)

    def test_staff_account_never_expires(self):
        staff = make_user(email="staff@example.com", is_staff=True)
        self.assertTrue(billing.has_access(staff))
        payload = billing.access_payload(staff)
        self.assertTrue(payload["access"])
        self.assertTrue(payload["unlimited"])
        self.assertIsNone(payload["days_left"])
        self.assertIsNone(payload["expires_at"])

    def test_staff_account_with_lapsed_subscription_keeps_access(self):
        staff = make_user(email="staff@example.com", is_staff=True)
        Subscription.objects.create(
            user=staff, status=Subscription.Status.EXPIRED,
            started_at=timezone.now() - timezone.timedelta(days=60),
            expires_at=timezone.now() - timezone.timedelta(days=30),
        )
        self.assertTrue(billing.has_access(staff))


class ApplyStatusTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.plan = make_plan()
        self.payment = Payment.objects.create(
            user=self.user, plan=self.plan, amount=Decimal("5.00"),
            merchant_reference="m", order_tracking_id="otid",
        )

    def test_complete_grants_access(self):
        billing.apply_status(self.payment, {"payment_status_code": 1})
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.COMPLETE)
        self.assertIsNotNone(self.payment.subscription)
        self.assertTrue(billing.has_access(self.user))

    def test_code_zero_is_failed(self):
        billing.apply_status(self.payment, {"payment_status_code": 0})
        self.assertEqual(self.payment.status, Payment.Status.FAILED)
        self.assertFalse(billing.has_access(self.user))

    def test_code_three_is_reversed(self):
        billing.apply_status(self.payment, {"payment_status_code": 3})
        self.assertEqual(self.payment.status, Payment.Status.REVERSED)

    def test_processing_code_stays_pending(self):
        billing.apply_status(self.payment, {"payment_status_code": 200})
        self.assertEqual(self.payment.status, Payment.Status.PENDING)
        self.assertFalse(billing.has_access(self.user))

    def test_missing_code_is_noop(self):
        billing.apply_status(self.payment, {"something": "else"})
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PENDING)


class GrantAccessTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.plan = make_plan(days=30)

    def _complete_payment(self, ref):
        return Payment.objects.create(
            user=self.user, plan=self.plan, amount=Decimal("5.00"),
            merchant_reference=ref, status=Payment.Status.COMPLETE,
        )

    def test_creates_subscription_from_now(self):
        sub = self._complete_payment("a").grant_access()
        self.assertIsNotNone(sub)
        self.assertEqual(sub.status, Subscription.Status.ACTIVE)
        self.assertAlmostEqual(sub.expires_at.date(), (timezone.now() + timezone.timedelta(days=30)).date())

    def test_renewal_stacks_on_future_expiry(self):
        Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.ACTIVE,
            started_at=timezone.now(), expires_at=timezone.now() + timezone.timedelta(days=10),
        )
        sub = self._complete_payment("b").grant_access()
        # Starts where the old term ends, so ~40 days out — no days are lost.
        self.assertAlmostEqual(sub.expires_at.date(), (timezone.now() + timezone.timedelta(days=40)).date())

    def test_idempotent(self):
        payment = self._complete_payment("c")
        first = payment.grant_access()
        second = payment.grant_access()
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(self.user.subscriptions.count(), 1)

    def test_non_complete_payment_grants_nothing(self):
        payment = Payment.objects.create(
            user=self.user, plan=self.plan, amount=Decimal("5.00"),
            merchant_reference="d", status=Payment.Status.PENDING,
        )
        self.assertIsNone(payment.grant_access())
        self.assertEqual(self.user.subscriptions.count(), 0)

    def test_grant_starts_now_without_existing_term(self):
        sub = Subscription.grant(self.user, 14)
        self.assertEqual(sub.status, Subscription.Status.ACTIVE)
        self.assertIsNone(sub.plan)
        self.assertAlmostEqual(sub.expires_at.date(), (timezone.now() + timezone.timedelta(days=14)).date())

    def test_grant_stacks_on_remaining_time(self):
        Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.ACTIVE,
            started_at=timezone.now(), expires_at=timezone.now() + timezone.timedelta(days=10),
        )
        sub = Subscription.grant(self.user, 7, plan=self.plan)
        self.assertEqual(sub.plan, self.plan)
        self.assertAlmostEqual(sub.expires_at.date(), (timezone.now() + timezone.timedelta(days=17)).date())

    def test_grant_ignores_lapsed_time(self):
        Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.EXPIRED,
            started_at=timezone.now() - timezone.timedelta(days=60),
            expires_at=timezone.now() - timezone.timedelta(days=30),
        )
        sub = Subscription.grant(self.user, 30)
        self.assertAlmostEqual(sub.expires_at.date(), (timezone.now() + timezone.timedelta(days=30)).date())


# --------------------------------------------------------------------------- #
# Billing views (Pesapal HTTP mocked at the client-function boundary)
# --------------------------------------------------------------------------- #
class CheckoutViewTests(TestCase):
    def setUp(self):
        self.plan = make_plan()
        self.user = make_user(first_name="Ada")
        self.client.force_login(self.user)
        self.url = "/api/billing/checkout/"

    def test_requires_login(self):
        self.client.logout()
        resp = post_json(self.client, self.url, {"plan": "monthly"})
        self.assertEqual(resp.status_code, 302)

    def test_success_returns_redirect_and_records_tracking_id(self):
        order = {"redirect_url": "https://pay/redirect", "order_tracking_id": "otid-9"}
        with mock.patch("catalog.pesapal.submit_order", return_value=order) as submit:
            resp = post_json(self.client, self.url, {"plan": "monthly", **checkout_consent()})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["redirect_url"], "https://pay/redirect")
        payment = Payment.objects.get(user=self.user)
        self.assertEqual(payment.order_tracking_id, "otid-9")
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(payment.amount, Decimal("5.00"))
        self.assertEqual(payment.discount_amount, Decimal("0.00"))
        self.assertTrue(AgreementAcceptance.objects.filter(
            user=self.user,
            document__document_type__code="subscriptions",
            source=AgreementAcceptance.Source.CHECKOUT,
        ).exists())
        # callback/cancellation URLs are absolute and point at our pages
        _, kwargs = submit.call_args
        self.assertTrue(kwargs["callback_url"].endswith("/payment-return.html"))
        self.assertTrue(kwargs["cancellation_url"].endswith("/plans.html"))

    def test_unknown_plan_404(self):
        resp = post_json(self.client, self.url, {"plan": "nope", **checkout_consent()})
        self.assertEqual(resp.status_code, 404)

    def test_checkout_requires_current_payment_agreements(self):
        with mock.patch("catalog.pesapal.submit_order") as submit:
            resp = post_json(self.client, self.url, {"plan": "monthly"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("accept", resp.json()["error"].lower())
        submit.assert_not_called()
        self.assertFalse(Payment.objects.filter(user=self.user).exists())

    def test_pesapal_error_marks_payment_failed(self):
        with mock.patch("catalog.pesapal.submit_order", side_effect=pesapal.PesapalError("gateway down")):
            resp = post_json(self.client, self.url, {"plan": "monthly", **checkout_consent()})
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["code"], "payments_unavailable")
        self.assertIn("still being set up", resp.json()["error"])
        self.assertNotIn("gateway down", resp.json()["error"])
        payment = Payment.objects.get(user=self.user)
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertIn("gateway down", payment.raw["error"])

    def test_account_without_email_is_rejected(self):
        no_email = User.objects.create_user(username="noemail", email="", password="pw123456")
        self.client.force_login(no_email)
        resp = post_json(self.client, self.url, {"plan": "monthly", **checkout_consent()})
        self.assertEqual(resp.status_code, 400)

    def _refer(self):
        return Referral.objects.create(inviter=make_user(email="inviter@example.com"), invitee=self.user)

    def _checkout(self, plan="monthly"):
        order = {"redirect_url": "https://pay/redirect", "order_tracking_id": "otid-discount"}
        with mock.patch("catalog.pesapal.submit_order", return_value=order):
            return post_json(self.client, self.url, {"plan": plan, **checkout_consent()})

    def test_referred_invitee_gets_20_percent_off_first_monthly_payment(self):
        self._refer()
        self.assertEqual(self._checkout().status_code, 200)
        payment = Payment.objects.get(user=self.user)
        self.assertEqual(payment.amount, Decimal("4.00"))
        self.assertEqual(payment.discount_amount, Decimal("1.00"))

    def test_discount_is_not_repeated_after_first_payment(self):
        self._refer()
        Payment.objects.create(
            user=self.user, plan=self.plan, amount=Decimal("4.00"),
            discount_amount=Decimal("1.00"), merchant_reference="first",
            status=Payment.Status.COMPLETE,
        )
        self.assertEqual(self._checkout().status_code, 200)
        payment = Payment.objects.exclude(merchant_reference="first").get(user=self.user)
        self.assertEqual(payment.amount, Decimal("5.00"))
        self.assertEqual(payment.discount_amount, Decimal("0.00"))

    def test_discount_does_not_apply_to_other_cycles(self):
        make_plan(code="weekly", name="Weekly", days=7, price="1.99", cycle="weekly")
        self._refer()
        self.assertEqual(self._checkout(plan="weekly").status_code, 200)
        payment = Payment.objects.get(user=self.user)
        self.assertEqual(payment.amount, Decimal("1.99"))
        self.assertEqual(payment.discount_amount, Decimal("0.00"))


class VerifyViewTests(TestCase):
    def setUp(self):
        self.plan = make_plan()
        self.user = make_user()
        self.payment = Payment.objects.create(
            user=self.user, plan=self.plan, amount=Decimal("5.00"),
            merchant_reference="mref", order_tracking_id="otid",
        )
        self.client.force_login(self.user)
        self.url = "/api/billing/verify/"

    def test_verify_completes_and_grants_access(self):
        with mock.patch("catalog.pesapal.transaction_status", return_value={"payment_status_code": 1}):
            resp = self.client.get(self.url, {"OrderTrackingId": "otid"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["payment"]["status"], Payment.Status.COMPLETE)
        self.assertTrue(body["access"]["access"])

    def test_verify_accepts_merchant_reference_snake_case(self):
        with mock.patch("catalog.pesapal.transaction_status", return_value={"payment_status_code": 1}):
            resp = self.client.get(self.url, {"merchant_reference": "mref"})
        self.assertEqual(resp.status_code, 200)

    def test_unknown_payment_404(self):
        resp = self.client.get(self.url, {"OrderTrackingId": "does-not-exist"})
        self.assertEqual(resp.status_code, 404)

    def test_payment_scoped_to_current_user(self):
        other = make_user(email="other@example.com")
        self.client.force_login(other)
        resp = self.client.get(self.url, {"OrderTrackingId": "otid"})
        self.assertEqual(resp.status_code, 404)

    def test_never_submitted_payment_400(self):
        self.payment.order_tracking_id = None
        self.payment.save(update_fields=["order_tracking_id"])
        resp = self.client.get(self.url, {"merchant_reference": "mref"})
        self.assertEqual(resp.status_code, 400)

    def test_pesapal_error_returns_502(self):
        with mock.patch("catalog.pesapal.transaction_status", side_effect=pesapal.PesapalError("timeout")):
            resp = self.client.get(self.url, {"OrderTrackingId": "otid"})
        self.assertEqual(resp.status_code, 502)


class IpnViewTests(TestCase):
    def setUp(self):
        self.plan = make_plan()
        self.user = make_user()
        self.payment = Payment.objects.create(
            user=self.user, plan=self.plan, amount=Decimal("5.00"),
            merchant_reference="mref", order_tracking_id="otid",
        )
        self.url = "/api/billing/ipn/"

    def test_ipn_completes_payment_via_get(self):
        with mock.patch("catalog.pesapal.transaction_status", return_value={"payment_status_code": 1}):
            resp = self.client.get(self.url, {"OrderTrackingId": "otid"})
        self.assertEqual(resp.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.COMPLETE)
        self.assertTrue(billing.has_access(self.user))

    def test_ipn_accepts_post_without_csrf(self):
        with mock.patch("catalog.pesapal.transaction_status", return_value={"payment_status_code": 1}):
            resp = self.client.post(self.url, {"OrderTrackingId": "otid"})
        self.assertEqual(resp.status_code, 200)

    def test_ipn_ignores_unknown_reference(self):
        resp = self.client.get(self.url, {"OrderTrackingId": "nope"})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ignored"])

    def test_ipn_transient_error_returns_502_for_retry(self):
        with mock.patch("catalog.pesapal.transaction_status", side_effect=pesapal.PesapalError("boom")):
            resp = self.client.get(self.url, {"OrderTrackingId": "otid"})
        self.assertEqual(resp.status_code, 502)


class BillingInfoViewTests(TestCase):
    def setUp(self):
        self.active = make_plan(code="monthly", name="Monthly", active=True)
        self.inactive = make_plan(code="legacy", name="Legacy", active=False)
        self.user = make_user()

    def test_plans_lists_active_only(self):
        resp = self.client.get("/api/billing/plans/")
        codes = [p["id"] for p in resp.json()]
        self.assertIn("monthly", codes)
        self.assertNotIn("legacy", codes)

    def test_billing_me_requires_login(self):
        self.assertEqual(self.client.get("/api/billing/me/").status_code, 302)

    def test_billing_me_returns_access_and_payments(self):
        Payment.objects.create(
            user=self.user, plan=self.active, amount=Decimal("5.00"),
            merchant_reference="m", status=Payment.Status.COMPLETE,
        )
        self.client.force_login(self.user)
        body = self.client.get("/api/billing/me/").json()
        self.assertIn("access", body)
        self.assertEqual(len(body["payments"]), 1)


class SessionViewTests(TestCase):
    def test_me_returns_null_user_when_signed_out(self):
        resp = self.client.get("/api/auth/me/")
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.json()["user"])

    def test_me_returns_user_and_is_not_cached(self):
        user = make_user()
        self.client.force_login(user)
        resp = self.client.get("/api/auth/me/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["user"]["email"], user.email)
        self.assertIn("no-store", resp["Cache-Control"])


class EmailValidationTests(TestCase):
    def test_signup_rejects_a_malformed_email(self):
        resp = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "A", "email": "not-an-email", "password": "pw123456"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("valid email", resp.json()["error"])
        self.assertFalse(User.objects.filter(first_name="A").exists())

    def test_login_treats_a_non_email_identifier_as_a_username(self):
        resp = post_json(
            self.client,
            "/api/auth/login/",
            {"identifier": "abc@gmail", "password": "pw123456"},
        )
        self.assertEqual(resp.status_code, 401)
        self.assertIn("No matching Fena Tulabe account", resp.json()["error"])

    def test_login_requires_an_identifier(self):
        resp = post_json(
            self.client,
            "/api/auth/login/",
            {"identifier": "  ", "password": "pw123456"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("username or email", resp.json()["error"])


@override_settings(
    EMAIL_DNS_CHECK=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "input-validation-tests"}},
)
class InputValidationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = make_user(email="profile@example.com")
        self.client.force_login(self.user)
        session = self.client.session
        session["fena_password_at"] = timezone.now().timestamp()
        session.save()

    def update_profile(self, **payload):
        return post_json(self.client, "/api/profile/", payload)

    def test_json_endpoints_reject_non_object_bodies(self):
        endpoints = (
            "/api/auth/login/",
            "/api/auth/signup/",
            "/api/auth/verify-code/",
            "/api/auth/password-reset/",
            "/api/auth/session/touch/",
            "/api/vjs/apply/",
            "/api/watchlist/add/",
            "/api/profile/",
            "/api/billing/checkout/",
            "/api/bunny/webhook/",
            "/api/legal/accept/",
            "/api/legal/cookies/",
            "/api/legal/account/deletion/",
        )
        for endpoint in endpoints:
            for payload in ([], "text", None, 42):
                with self.subTest(endpoint=endpoint, payload=payload):
                    response = self.client.post(
                        endpoint,
                        data=json.dumps(payload),
                        content_type="application/json",
                    )
                    self.assertEqual(response.status_code, 400)

    def test_json_endpoints_reject_invalid_utf8(self):
        for endpoint in ("/api/auth/login/", "/api/legal/cookies/"):
            with self.subTest(endpoint=endpoint):
                response = self.client.post(
                    endpoint,
                    data=b"\xff",
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400)

    def test_non_string_fields_return_validation_errors(self):
        cases = (
            ("/api/auth/login/", {"identifier": [], "password": "pw123456"}),
            ("/api/auth/signup/", {"email": [], "password": "pw123456"}),
            ("/api/auth/verify-code/", {"email": [], "code": []}),
            ("/api/vjs/apply/", {"name": [], "languages": []}),
            ("/api/watchlist/add/", {"id": []}),
            ("/api/profile/", {"name": [], "email": []}),
            ("/api/legal/accept/", {"scope": [], "agreements": {}}),
            ("/api/legal/account/deletion/", {"confirmation": [], "acknowledge": True}),
        )
        for endpoint, payload in cases:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(post_json(self.client, endpoint, payload).status_code, 400)

    def test_session_touch_requires_a_boolean(self):
        response = post_json(self.client, "/api/auth/session/touch/", {"watching": "false"})
        self.assertEqual(response.status_code, 400)

    def test_login_requires_a_password_without_counting_a_failure(self):
        response = post_json(
            self.client,
            "/api/auth/login/",
            {"identifier": self.user.email, "password": []},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(LoginGuard.objects.exists())

    def test_cookie_preferences_accept_only_actual_booleans(self):
        response = post_json(
            self.client,
            "/api/legal/cookies/",
            {"analytics": "true", "marketing": 1},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["preferences"]["analytics"])
        self.assertFalse(response.json()["preferences"]["marketing"])

    def test_profile_rejects_an_invalid_email(self):
        response = self.update_profile(name="Valid Name", email="not-an-email")
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "profile@example.com")

    def test_profile_rejects_an_oversized_name(self):
        response = self.update_profile(name="x" * 151, email=self.user.email)
        self.assertEqual(response.status_code, 400)

    def test_profile_rejects_an_oversized_email(self):
        response = self.update_profile(name="Valid Name", email="x" * 255 + "@example.com")
        self.assertEqual(response.status_code, 400)

    def test_profile_rejects_a_case_insensitive_duplicate_email(self):
        User.objects.create_user(username="other-user", email="Other@Example.com")
        response = self.update_profile(name="Valid Name", email="other@example.com")
        self.assertEqual(response.status_code, 400)

    def test_profile_rejects_a_username_collision(self):
        User.objects.create_user(username="taken@example.com", email="different@example.com")
        response = self.update_profile(name="Valid Name", email="taken@example.com")
        self.assertEqual(response.status_code, 400)

    def test_profile_accepts_a_valid_update(self):
        response = self.update_profile(name="Updated Name", email="updated@example.com")
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Updated Name")
        self.assertEqual(self.user.email, "updated@example.com")
        self.assertEqual(self.user.username, "updated@example.com")

    def test_profile_preserves_a_valid_username_for_a_long_email(self):
        email = "a" * 64 + "@" + ".".join(["b" * 50] * 3) + ".com"
        response = self.update_profile(name="Updated Name", email=email)
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, email)
        self.assertLessEqual(len(self.user.username), 150)

    def test_password_toggle_assets_are_loaded_on_site_and_admin(self):
        site_page = self.client.get("/login.html")
        self.assertContains(site_page, "password-toggle.js")
        self.assertContains(site_page, "password-toggle.css")
        admin_page = self.client.get("/admin/login/")
        self.assertContains(admin_page, "password-toggle.js")
        self.assertContains(admin_page, "password-toggle.css")
        self.assertContains(admin_page, 'autocomplete="current-password"')

    def test_star_rating_uses_local_orange_font_awesome_icons(self):
        app_js = Path(settings.BASE_DIR, "static", "app.js").read_text(encoding="utf-8")
        style_css = Path(settings.BASE_DIR, "static", "style.css").read_text(encoding="utf-8")
        site_page = self.client.get("/login.html")

        self.assertIn("function starRatingMarkup", app_js)
        self.assertIn('fa-star${checked ? " checked" : ""}', app_js)
        self.assertIn(".star-rating .fa-star.checked", style_css)
        self.assertIn("#ff9800", style_css)
        self.assertContains(site_page, "vendor/fa/css/all.min.css")
        self.assertNotIn("cdnjs.cloudflare.com", app_js + style_css)


class ProfilePictureUploadTests(TestCase):
    def setUp(self):
        self.user = make_user(email="picture@example.com")
        self.client.force_login(self.user)
        session = self.client.session
        session["fena_password_at"] = timezone.now().timestamp()
        session.save()

    @staticmethod
    def image_upload(name="profile.png", image_format="PNG", size=(32, 32)):
        output = BytesIO()
        Image.new("RGB", size, color=(30, 180, 20)).save(output, format=image_format)
        return SimpleUploadedFile(name, output.getvalue(), content_type=f"image/{image_format.lower()}")

    def test_profile_picture_upload_is_saved_and_returned_in_user_payload(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                "/api/profile/picture/",
                {"image": self.image_upload()},
            )
            self.assertEqual(response.status_code, 200)
            profile = AccountProfile.objects.get(user=self.user)
            self.assertTrue(Path(media_root, profile.picture.name).is_file())
            self.assertEqual(response.json()["profile_picture"], profile.picture.url)

    def test_profile_picture_upload_rejects_non_image_files(self):
        response = self.client.post(
            "/api/profile/picture/",
            {"image": SimpleUploadedFile("profile.png", b"not an image", content_type="image/png")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(AccountProfile.objects.filter(user=self.user).exists())

    def test_profile_picture_upload_rejects_files_over_five_megabytes(self):
        response = self.client.post(
            "/api/profile/picture/",
            {
                "image": SimpleUploadedFile(
                    "profile.png",
                    b"x" * (5 * 1024 * 1024 + 1),
                    content_type="image/png",
                )
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("5 MB", response.json()["error"])
        self.assertFalse(AccountProfile.objects.filter(user=self.user).exists())

    @mock.patch.dict("os.environ", {"VERCEL": "1"})
    def test_profile_picture_upload_explains_read_only_deployments(self):
        response = self.client.post(
            "/api/profile/picture/",
            {"image": self.image_upload()},
        )
        self.assertEqual(response.status_code, 503)
        self.assertIn("writable media storage", response.json()["error"])


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "email-signup-validation-tests"}})
class EmailSignupValidationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def signup(self, email):
        return post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "New Viewer", "email": email, "password": "pw123456", **registration_consent()},
        )

    def test_disposable_domain_is_rejected(self):
        resp = self.signup("throwaway@mailinator.com")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Disposable", resp.json()["error"])
        self.assertFalse(User.objects.filter(email="throwaway@mailinator.com").exists())

    def test_non_deliverable_domain_is_rejected(self):
        with mock.patch("catalog.email_validation.domain_accepts_mail", return_value=False):
            resp = self.signup("person@no-mx.example")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("can't receive mail", resp.json()["error"])
        self.assertFalse(User.objects.filter(email="person@no-mx.example").exists())

    def test_deliverable_domain_is_accepted(self):
        with mock.patch("catalog.email_validation.domain_accepts_mail", return_value=True):
            resp = self.signup("person@business.example")
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(SignupChallenge.objects.count(), 1)
        self.assertFalse(User.objects.filter(email="person@business.example").exists())

    def check(self, email):
        return post_json(self.client, "/api/auth/email-check/", {"email": email})

    def test_preflight_rejects_a_malformed_email(self):
        resp = self.check("not-an-email")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("valid email", resp.json()["error"])

    def test_preflight_rejects_a_disposable_domain(self):
        with mock.patch("catalog.email_validation.domain_accepts_mail", return_value=True):
            resp = self.check("throwaway@mailinator.com")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Disposable", resp.json()["error"])

    def test_preflight_rejects_a_non_deliverable_domain(self):
        with mock.patch("catalog.email_validation.domain_accepts_mail", return_value=False):
            resp = self.check("person@no-mx.example")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("can't receive mail", resp.json()["error"])

    def test_preflight_accepts_a_deliverable_domain(self):
        with mock.patch("catalog.email_validation.domain_accepts_mail", return_value=True):
            resp = self.check("Person@Business.Example")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        self.assertEqual(resp.json()["email"], "person@business.example")

    def test_preflight_does_not_reveal_existing_accounts(self):
        make_user(email="taken@example.com")
        with mock.patch("catalog.email_validation.domain_accepts_mail", return_value=True):
            resp = self.check("taken@example.com")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])


@override_settings(
    EMAIL_DNS_CHECK=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    TRIAL_DAYS=7,
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "signup-verification-tests"}},
)
class SignupVerificationTests(TestCase):
    SIGNUP = "/api/auth/signup/"
    CHECK = "/api/auth/verify-code/"
    VERIFY = "/api/auth/verify-email/"
    RESEND = "/api/auth/verify-email/resend/"

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def signup(self, email="new@example.com", **extra):
        return post_json(
            self.client, self.SIGNUP,
            {"name": "New Viewer", "email": email, "password": "pw123456", **registration_consent(), **extra},
        )

    def code_from_last_mail(self):
        match = re.search(r"code is: (\d{6})", mail.outbox[-1].body)
        self.assertIsNotNone(match, mail.outbox[-1].body)
        return match.group(1)

    def verify(self, code=None, email="new@example.com", **extra):
        return post_json(
            self.client, self.VERIFY,
            {"email": email, "code": code if code is not None else self.code_from_last_mail(),
             "name": "New Viewer", "password": "pw123456", **registration_consent(), **extra},
        )

    def resend(self, email="new@example.com"):
        return post_json(self.client, self.RESEND, {"email": email})

    def allow_resend(self, challenge):
        challenge.sent_at = timezone.now() - timedelta(seconds=settings.EMAIL_OTP_RESEND_SECONDS + 1)
        challenge.save(update_fields=["sent_at"])

    def assert_no_signup_effects(self, email="new@example.com"):
        self.assertFalse(User.objects.filter(email__iexact=email).exists())
        self.assertFalse(Subscription.objects.filter(user__email__iexact=email).exists())
        self.assertFalse(Referral.objects.filter(invitee__email__iexact=email).exists())

    def test_signup_stores_only_nonpersonal_challenge(self):
        inviter = make_user(email="inviter@example.com")
        ref = ReferralProfile.for_user(inviter).code
        resp = self.signup(ref=ref)
        self.assertEqual(resp.status_code, 202)
        self.assertTrue(resp.json()["requires_verification"])
        self.assert_no_signup_effects()
        challenge = SignupChallenge.objects.get()
        fields = {field.name for field in SignupChallenge._meta.concrete_fields}
        self.assertEqual(fields - {challenge._meta.pk.name}, {
            "email_key", "code_hash", "expires_at", "sent_at", "attempts", "resend_count",
        })
        self.assertNotEqual(challenge.email_key, "new@example.com")
        self.assertNotEqual(challenge.email_key, sha256(b"new@example.com").hexdigest())
        self.assertNotIn("new@example.com", str(challenge.email_key))
        self.assertTrue(check_password(self.code_from_last_mail(), challenge.code_hash))
        self.assertNotEqual(self.code_from_last_mail(), challenge.code_hash)
        for value in ("New Viewer", "new@example.com", "pw123456", ref):
            self.assertNotIn(value, str(list(SignupChallenge.objects.values())))
        self.assertEqual(len(mail.outbox), 1)

    def test_correct_code_creates_account_and_trial_once(self):
        self.assertEqual(self.signup().status_code, 202)
        code = self.code_from_last_mail()
        self.assertEqual(self.verify(code).status_code, 200)
        user = User.objects.get(email="new@example.com")
        self.assertTrue(user.is_active)
        self.assertTrue(user.check_password("pw123456"))
        self.assertEqual(user.subscriptions.count(), 1)
        self.assertFalse(SignupChallenge.objects.exists())
        self.assertNotEqual(self.verify(code).status_code, 200)
        self.assertEqual(User.objects.filter(email__iexact=user.email).count(), 1)
        self.assertEqual(user.subscriptions.count(), 1)

    def test_long_valid_email_gets_a_django_sized_username(self):
        email = "a" * 64 + "@" + ".".join(["b" * 50] * 3) + ".com"
        self.assertEqual(self.signup(email=email).status_code, 202)
        self.assertEqual(self.verify(email=email).status_code, 200)
        user = User.objects.get(email=email)
        self.assertLessEqual(len(user.username), 150)
        login = post_json(
            self.client,
            "/api/auth/login/",
            {"identifier": email, "password": "pw123456"},
        )
        self.assertEqual(login.status_code, 200)

    def test_verification_uses_submitted_details_not_signup_details(self):
        self.signup()
        self.assertEqual(self.verify(name="Verified Name", password="different123").status_code, 200)
        user = User.objects.get(email="new@example.com")
        self.assertEqual(user.get_full_name(), "Verified Name")
        self.assertTrue(user.check_password("different123"))
        self.assertFalse(user.check_password("pw123456"))

    def test_new_challenge_requires_name_and_password(self):
        self.signup()
        response = post_json(self.client, self.VERIFY, {
            "email": "new@example.com", "code": self.code_from_last_mail(),
        })
        self.assertNotEqual(response.status_code, 200)
        self.assert_no_signup_effects()

    def test_signup_accepts_email_only_until_details_are_collected(self):
        response = post_json(self.client, self.SIGNUP, {"email": "new@example.com", **registration_consent()})
        self.assertEqual(response.status_code, 202)
        self.assert_no_signup_effects()
        self.assertEqual(SignupChallenge.objects.count(), 1)

    def test_invalid_invite_at_verification_creates_no_account(self):
        self.signup()
        response = self.verify(ref="BADCODE1")
        self.assertNotEqual(response.status_code, 200)
        self.assert_no_signup_effects()
        self.assertEqual(SignupChallenge.objects.count(), 1)

    def test_code_check_shows_verified_without_creating_account(self):
        self.signup()
        code = self.code_from_last_mail()
        response = post_json(self.client, self.CHECK, {"email": "new@example.com", "code": code})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["verified"])
        self.assert_no_signup_effects()
        self.assertEqual(SignupChallenge.objects.count(), 1)
        self.assertEqual(self.verify(code).status_code, 200)

    def test_code_check_reports_failure_and_counts_the_attempt(self):
        self.signup()
        code = self.code_from_last_mail()
        wrong = f"{(int(code) + 1) % 1_000_000:06d}"
        response = post_json(self.client, self.CHECK, {"email": "new@example.com", "code": wrong})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["verified"])
        self.assert_no_signup_effects()
        challenge = SignupChallenge.objects.get()
        self.assertEqual(challenge.attempts, 1)
        self.assertEqual(self.verify(code).status_code, 200)

    def test_code_check_locks_after_the_attempt_limit(self):
        self.signup()
        code = self.code_from_last_mail()
        wrong = f"{(int(code) + 1) % 1_000_000:06d}"
        for _ in range(settings.EMAIL_OTP_MAX_ATTEMPTS):
            post_json(self.client, self.CHECK, {"email": "new@example.com", "code": wrong})
        challenge = SignupChallenge.objects.get()
        self.assertEqual(challenge.attempts, settings.EMAIL_OTP_MAX_ATTEMPTS)
        locked = post_json(self.client, self.CHECK, {"email": "new@example.com", "code": code})
        self.assertFalse(locked.json()["verified"])
        self.assertTrue(locked.json()["locked"])
        self.assert_no_signup_effects()

    def test_login_is_blocked_until_email_is_verified(self):
        self.signup()
        blocked = post_json(self.client, "/api/auth/login/", {
            "email": "new@example.com", "password": "pw123456",
        })
        self.assertNotEqual(blocked.status_code, 200)
        self.assert_no_signup_effects()
        self.assertEqual(self.verify().status_code, 200)
        allowed = post_json(self.client, "/api/auth/login/", {
            "email": "new@example.com", "password": "pw123456",
        })
        self.assertEqual(allowed.status_code, 200)

    def test_expired_code_fails_generically_without_creating_user_or_trial(self):
        self.signup()
        code = self.code_from_last_mail()
        SignupChallenge.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        expired = self.verify(code)
        unknown = self.verify(code, email="unknown@example.com")
        self.assertEqual(expired.status_code, unknown.status_code)
        self.assertNotEqual(expired.status_code, 200)
        self.assertEqual(expired.json(), unknown.json())
        self.assert_no_signup_effects()

    def test_wrong_code_is_generic_and_creates_no_user_or_trial(self):
        self.signup()
        actual = int(self.code_from_last_mail())
        wrong = f"{(actual + 1) % 1_000_000:06d}"
        failed = self.verify(wrong)
        unknown = self.verify(wrong, email="unknown@example.com")
        self.assertEqual(failed.status_code, unknown.status_code)
        self.assertNotEqual(failed.status_code, 200)
        self.assertEqual(failed.json(), unknown.json())
        self.assert_no_signup_effects()

    def test_attempt_limit_survives_resend_and_signup_until_expiry(self):
        self.signup()
        code = self.code_from_last_mail()
        wrong = f"{(int(code) + 1) % 1_000_000:06d}"
        for _ in range(settings.EMAIL_OTP_MAX_ATTEMPTS):
            self.assertNotEqual(self.verify(wrong).status_code, 200)
        challenge = SignupChallenge.objects.get()
        self.assertGreaterEqual(challenge.attempts, settings.EMAIL_OTP_MAX_ATTEMPTS)
        self.allow_resend(challenge)
        self.resend()
        self.assertEqual(self.signup().status_code, 202)
        challenge.refresh_from_db()
        self.assertGreaterEqual(challenge.attempts, settings.EMAIL_OTP_MAX_ATTEMPTS)
        self.assertNotEqual(self.verify(code).status_code, 200)
        self.assert_no_signup_effects()
        challenge.refresh_from_db()
        self.assertGreaterEqual(challenge.attempts, settings.EMAIL_OTP_MAX_ATTEMPTS)
        challenge.expires_at = timezone.now() - timedelta(seconds=1)
        challenge.save(update_fields=["expires_at"])
        self.assertEqual(self.signup().status_code, 202)
        self.assertEqual(self.verify().status_code, 200)

    def test_resend_rotates_code_without_resetting_attempts_or_expiry(self):
        self.signup()
        old_code = self.code_from_last_mail()
        wrong = f"{(int(old_code) + 1) % 1_000_000:06d}"
        self.assertNotEqual(self.verify(wrong).status_code, 200)
        challenge = SignupChallenge.objects.get()
        attempts, expires_at, resends = challenge.attempts, challenge.expires_at, challenge.resend_count
        self.allow_resend(challenge)
        # Ensure distinct OTPs without depending on a random collision not happening.
        new_code = f"{(int(old_code) + 2) % 1_000_000:06d}"
        with mock.patch("catalog.views.secrets.randbelow", return_value=int(new_code)):
            response = self.resend()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.code_from_last_mail(), new_code)
        challenge.refresh_from_db()
        self.assertEqual(challenge.attempts, attempts)
        self.assertEqual(challenge.expires_at, expires_at)
        self.assertEqual(challenge.resend_count, resends + 1)
        self.assertNotEqual(self.verify(old_code).status_code, 200)
        self.assertEqual(self.verify(new_code).status_code, 200)

    def test_resend_cooldown_and_unknown_address_are_generic(self):
        self.signup()
        immediate = self.resend()
        unknown = self.resend("nobody@example.com")
        self.assertEqual(immediate.status_code, 200)
        self.assertEqual(immediate.json(), unknown.json())
        self.assertEqual(len(mail.outbox), 1)
        self.assert_no_signup_effects()

    def test_resend_limit_cannot_reset_attempts_or_extend_expiry(self):
        self.signup()
        challenge = SignupChallenge.objects.get()
        wrong = f"{(int(self.code_from_last_mail()) + 1) % 1_000_000:06d}"
        self.assertNotEqual(self.verify(wrong).status_code, 200)
        challenge.refresh_from_db()
        attempts, expiry = challenge.attempts, challenge.expires_at
        for _ in range(6):
            self.allow_resend(challenge)
            self.resend()
            challenge.refresh_from_db()
        self.assertEqual(len(mail.outbox), 6)  # initial email plus the five allowed resends
        self.assertEqual(challenge.resend_count, 5)
        self.assertEqual(challenge.attempts, attempts)
        self.assertEqual(challenge.expires_at, expiry)
        self.assert_no_signup_effects()

    def test_expired_challenge_cannot_be_renewed_by_resend(self):
        self.signup()
        challenge = SignupChallenge.objects.get()
        self.allow_resend(challenge)
        challenge.expires_at = timezone.now() - timedelta(seconds=1)
        challenge.save(update_fields=["expires_at"])
        self.resend()
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotEqual(self.verify().status_code, 200)
        self.assert_no_signup_effects()

    def test_failed_signup_mail_never_creates_account_or_trial(self):
        with mock.patch("catalog.views.send_mail", side_effect=OSError("smtp unavailable")):
            response = self.signup()
        self.assertNotEqual(response.status_code, 200)
        self.assert_no_signup_effects()
        self.assertEqual(len(mail.outbox), 0)

    def test_failed_resend_preserves_previous_code_and_attempts(self):
        self.signup()
        code = self.code_from_last_mail()
        wrong = f"{(int(code) + 1) % 1_000_000:06d}"
        self.assertNotEqual(self.verify(wrong).status_code, 200)
        challenge = SignupChallenge.objects.get()
        self.allow_resend(challenge)
        old_state = (challenge.code_hash, challenge.attempts, challenge.expires_at, challenge.resend_count)
        with mock.patch("catalog.views.send_mail", side_effect=OSError("smtp unavailable")):
            self.resend()
        challenge.refresh_from_db()
        self.assertEqual((challenge.code_hash, challenge.attempts, challenge.expires_at, challenge.resend_count), old_state)
        self.assert_no_signup_effects()
        self.assertEqual(self.verify(code).status_code, 200)

    def test_existing_addresses_receive_same_signup_response(self):
        make_user(email="active@example.com")
        make_user(email="inactive@example.com", is_active=False)
        new = self.signup(email="new@example.com")
        active = self.signup(email="active@example.com")
        inactive = self.signup(email="inactive@example.com")
        self.assertEqual([new.status_code, active.status_code, inactive.status_code], [202, 202, 202])
        self.assertEqual(new.json(), active.json())
        self.assertEqual(new.json(), inactive.json())

    def test_existing_inactive_signup_never_changes_account(self):
        user = make_user(email="new@example.com", password="original123", is_active=False, first_name="Original")
        password_hash = user.password
        self.assertEqual(self.signup(name="Attacker", password="replacement123").status_code, 202)
        response = self.verify("123456", name="Attacker", password="replacement123")
        self.assertNotEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertEqual(user.first_name, "Original")
        self.assertEqual(user.password, password_hash)
        self.assertEqual(user.subscriptions.count(), 0)

    def test_existing_inactive_account_is_not_overwritten_even_with_valid_challenge(self):
        self.signup()
        code = self.code_from_last_mail()
        user = make_user(email="new@example.com", password="original123", is_active=False, first_name="Original")
        password_hash = user.password
        self.assertNotEqual(self.verify(code, name="Attacker", password="replacement123").status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertEqual(user.first_name, "Original")
        self.assertEqual(user.password, password_hash)
        self.assertEqual(user.subscriptions.count(), 0)
        self.assertFalse(Referral.objects.filter(invitee=user).exists())

    def test_legacy_email_verification_proves_ownership_of_inactive_account(self):
        user = make_user(email="legacy@example.com", password="original123", is_active=False, first_name="Legacy")
        EmailVerification.objects.create(
            user=user, code_hash=make_password("123456"),
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        response = post_json(self.client, self.VERIFY, {"email": user.email, "code": "123456", **registration_consent()})
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertEqual(user.first_name, "Legacy")
        self.assertTrue(user.check_password("original123"))
        self.assertEqual(user.subscriptions.count(), 1)
        self.assertNotEqual(post_json(self.client, self.VERIFY, {"email": user.email, "code": "123456"}).status_code, 200)
        self.assertEqual(user.subscriptions.count(), 1)

    def test_referral_is_recorded_only_after_verification_and_only_once(self):
        inviter = make_user(email="inviter@example.com")
        ref = ReferralProfile.for_user(inviter).code.lower()
        self.assertEqual(self.signup(email="friend@example.com", ref=ref).status_code, 202)
        code = self.code_from_last_mail()
        self.assert_no_signup_effects("friend@example.com")
        self.assertEqual(self.verify(code, email="friend@example.com", ref=ref).status_code, 200)
        self.assertEqual(Referral.objects.filter(inviter=inviter, invitee__email="friend@example.com").count(), 1)
        self.assertNotEqual(self.verify(code, email="friend@example.com", ref=ref).status_code, 200)
        self.assertEqual(Referral.objects.filter(inviter=inviter, invitee__email="friend@example.com").count(), 1)
        self.assertEqual(Subscription.objects.filter(user__email="friend@example.com").count(), 1)

    def test_password_reset_does_not_activate_challenge(self):
        self.signup()
        post_json(self.client, "/api/auth/password-reset/", {"email": "new@example.com"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(SignupChallenge.objects.count(), 1)
        self.assert_no_signup_effects()

    @override_settings(EMAIL_SIGNUP_RATE_PER_HOUR=2)
    def test_signup_is_rate_limited_per_network(self):
        self.assertEqual(self.signup(email="one@example.com").status_code, 202)
        self.assertEqual(self.signup(email="two@example.com").status_code, 202)
        self.assertEqual(self.signup(email="three@example.com").status_code, 429)



class SessionAssertionsMixin:
    SHORT_AGE = 1200
    REMEMBER_AGE = 30 * 86400

    def assert_expiry_near(self, key, seconds):
        expiry = Session.objects.get(session_key=key).expire_date
        self.assertAlmostEqual((expiry - timezone.now()).total_seconds(), seconds, delta=10)
        return expiry

    def assert_sliding(self, client, key, path, seconds, cookie_name):
        # Move the stored deadline back without changing the session payload.
        old = timezone.now() + timedelta(seconds=seconds - 60)
        Session.objects.filter(session_key=key).update(expire_date=old)
        response = client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertGreater(self.assert_expiry_near(key, seconds), old + timedelta(seconds=50))
        self.assertEqual(response.cookies[cookie_name].value, key)
        return response

    def assert_cookie_age(self, response, name, remembered):
        cookie = response.cookies[name]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        if remembered:
            self.assertAlmostEqual(int(cookie["max-age"]), self.REMEMBER_AGE, delta=10)
        else:
            self.assertEqual(cookie["max-age"], "")
            self.assertEqual(cookie["expires"], "")


@override_settings(EMAIL_DNS_CHECK=False)
class SessionLifetimeTests(SessionAssertionsMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user(email="login@example.com")

    def login(self, **extra):
        return post_json(
            self.client, "/api/auth/login/",
            {"email": self.user.email, "password": "pw123456", **extra},
        )

    def test_short_session_has_browser_cookie_and_sliding_database_expiry(self):
        response = self.login(remember=False)
        self.assertEqual(response.status_code, 200)
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assert_cookie_age(response, settings.SESSION_COOKIE_NAME, False)
        self.assert_expiry_near(key, self.SHORT_AGE)
        self.assertFalse(RememberToken.objects.exists())
        refreshed = self.assert_sliding(self.client, key, "/api/auth/me/", self.SHORT_AGE, settings.SESSION_COOKIE_NAME)
        self.assertEqual(refreshed.json()["user"]["email"], self.user.email)
        self.assert_cookie_age(refreshed, settings.SESSION_COOKIE_NAME, False)

    def test_remembered_session_has_persistent_cookie_and_sliding_database_expiry(self):
        response = self.login(remember=True)
        self.assertEqual(response.status_code, 200)
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assert_cookie_age(response, settings.SESSION_COOKIE_NAME, True)
        self.assert_expiry_near(key, self.REMEMBER_AGE)
        self.assertAlmostEqual(self.client.session["fena_password_at"], timezone.now().timestamp(), delta=10)
        self.assertNotIn("remember_me", response.cookies)
        self.assertFalse(RememberToken.objects.exists())
        refreshed = self.assert_sliding(self.client, key, "/api/auth/me/", self.REMEMBER_AGE, settings.SESSION_COOKIE_NAME)
        self.assert_cookie_age(refreshed, settings.SESSION_COOKIE_NAME, True)

    def test_missing_flag_behaves_like_unchecked(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assert_cookie_age(response, settings.SESSION_COOKIE_NAME, False)
        self.assert_expiry_near(self.client.session.session_key, self.SHORT_AGE)

    def test_browser_restart_keeps_only_a_persistent_session(self):
        for remembered in (False, True):
            with self.subTest(remembered=remembered):
                self.client = Client()
                response = self.login(remember=remembered)
                fresh = Client()
                for name, cookie in response.cookies.items():
                    if cookie["max-age"]:
                        fresh.cookies[name] = cookie.value
                user = fresh.get("/api/auth/me/").json()["user"]
                if remembered:
                    self.assertEqual(user["email"], self.user.email)
                else:
                    self.assertIsNone(user)

    @override_settings(SESSION_COOKIE_SECURE=True)
    def test_secure_cookie_flag_is_set_when_enabled(self):
        response = self.login(remember=True)
        self.assertTrue(response.cookies[settings.SESSION_COOKIE_NAME]["secure"])

    def test_json_remember_accepts_only_boolean(self):
        for value in ("true", "false", "1", 1, 0, None, [], {}):
            with self.subTest(value=value):
                client = Client()
                response = post_json(client, "/api/auth/login/", {
                    "email": self.user.email, "password": "pw123456", "remember": value,
                })
                if response.status_code == 200:
                    self.assert_cookie_age(response, settings.SESSION_COOKIE_NAME, False)
                    self.assert_expiry_near(client.session.session_key, self.SHORT_AGE)
                else:
                    self.assertEqual(response.status_code, 400)
                    self.assertNotIn("_auth_user_id", client.session)

    def test_signup_does_not_start_a_session_before_verification(self):
        resp = post_json(
            self.client, "/api/auth/signup/",
            {"name": "New Viewer", "email": "new@example.com", "password": "pw123456", **registration_consent()},
        )
        self.assertEqual(resp.status_code, 202)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertNotIn("fena_login_at", self.client.session)

    def test_expired_database_session_cannot_authenticate(self):
        for remembered in (False, True):
            with self.subTest(remembered=remembered):
                self.client = Client()
                self.assertEqual(self.login(remember=remembered).status_code, 200)
                key = self.client.session.session_key
                Session.objects.filter(session_key=key).update(expire_date=timezone.now() - timedelta(seconds=1))
                response = self.client.get("/api/auth/me/")
                self.assertTrue(response.status_code == 401 or (response.status_code == 200 and response.json()["user"] is None))
                self.assertNotIn("_auth_user_id", self.client.session)
                page = self.client.get("/watch.html?id=blue-hour")
                self.assertEqual(page.status_code, 302)
                self.assertIn("/login.html", page["Location"])
                self.assertIn("next=", page["Location"])

    def test_remembered_browsing_survives_more_than_twenty_minutes(self):
        self.assertEqual(self.login(remember=True).status_code, 200)
        key = self.client.session.session_key
        session = self.client.session
        past = timezone.now().timestamp() - 21 * 60
        session["fena_password_at"] = past
        session["fena_login_at"] = past
        session["fena_last_seen"] = past
        session.save()
        for _ in range(2):
            response = self.client.get("/api/auth/me/")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["user"]["email"], self.user.email)
            self.assertEqual(self.client.session.session_key, key)
            self.assert_expiry_near(key, self.REMEMBER_AGE)

    def test_heartbeat_refreshes_database_expiry(self):
        self.assertEqual(self.login(remember=False).status_code, 200)
        key = self.client.session.session_key
        old = timezone.now() + timedelta(seconds=self.SHORT_AGE - 60)
        Session.objects.filter(session_key=key).update(expire_date=old)
        self.assertEqual(self.client.post("/api/auth/session/touch/").status_code, 200)
        self.assertGreater(self.assert_expiry_near(key, self.SHORT_AGE), old + timedelta(seconds=50))

    @override_settings(GOOGLE_CLIENT_ID="client", GOOGLE_CLIENT_SECRET="secret")
    def test_google_login_defaults_to_short_browser_session(self):
        start = self.client.get("/api/auth/google/")
        self.assertEqual(start.status_code, 302)
        state = self.client.session["google_oauth"]["state"]
        token_response = mock.Mock()
        token_response.json.return_value = {"access_token": "access"}
        profile_response = mock.Mock()
        profile_response.json.return_value = {"email": self.user.email, "email_verified": True}
        with mock.patch("catalog.views.requests.post", return_value=token_response), \
                mock.patch("catalog.views.requests.get", return_value=profile_response):
            response = self.client.get("/api/auth/google/callback/", {"state": state, "code": "code"})
        self.assertEqual(response.status_code, 302)
        self.assert_cookie_age(response, settings.SESSION_COOKIE_NAME, False)
        self.assert_expiry_near(self.client.session.session_key, self.SHORT_AGE)
        self.assertEqual(self.client.get("/api/auth/me/").json()["user"]["email"], self.user.email)

    @override_settings(GOOGLE_CLIENT_ID="client", GOOGLE_CLIENT_SECRET="secret")
    def test_google_login_honors_remember_choice(self):
        self.client.get("/api/auth/google/", {"remember": "1"})
        saved = self.client.session["google_oauth"]
        self.assertTrue(saved["remember"])
        token_response = mock.Mock()
        token_response.json.return_value = {"access_token": "access"}
        profile_response = mock.Mock()
        profile_response.json.return_value = {"email": self.user.email, "email_verified": True}
        with mock.patch("catalog.views.requests.post", return_value=token_response), \
                mock.patch("catalog.views.requests.get", return_value=profile_response):
            response = self.client.get("/api/auth/google/callback/", {"state": saved["state"], "code": "code"})
        self.assert_cookie_age(response, settings.SESSION_COOKIE_NAME, True)
        self.assert_expiry_near(self.client.session.session_key, self.REMEMBER_AGE)


class LoginSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="viewer",
            email="viewer@example.com",
            password="pw123456",
        )

    def attempt(self, identifier=None, password="wrong-password", client=None, **extra):
        body = {
            "identifier": identifier,
            "password": password,
            **extra,
        }
        return post_json(client or self.client, "/api/auth/login/", body)

    def account_guard(self):
        return LoginGuard.objects.get(scope=LoginGuard.Scope.ACCOUNT, user=self.user)

    def lock_account(self):
        for _ in range(settings.LOGIN_FAILURE_LIMIT):
            response = self.attempt(self.user.email)
        self.assertEqual(response.status_code, 429)
        return self.account_guard()

    def test_username_email_and_case_variants_can_sign_in(self):
        for identifier in ("viewer", "VIEWER", "viewer@example.com", "VIEWER@EXAMPLE.COM"):
            with self.subTest(identifier=identifier):
                client = Client()
                response = self.attempt(identifier, password="pw123456", client=client)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(client.session["_auth_user_id"], str(self.user.pk))

    def test_legacy_email_field_still_signs_in(self):
        response = post_json(
            self.client,
            "/api/auth/login/",
            {"email": self.user.email, "password": "pw123456"},
        )
        self.assertEqual(response.status_code, 200)

    def test_five_failures_lock_both_username_and_email_and_email_once(self):
        for index, remaining in ((0, 4), (1, 3), (2, 2), (3, 1)):
            identifier = self.user.username if index % 2 == 0 else self.user.email.upper()
            response = self.attempt(identifier)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json()["remaining"], remaining)
            if remaining in (1, 2):
                self.assertIn(f"{remaining} attempt(s) remain", response.json()["error"])
        self.assertEqual(len(mail.outbox), 0)

        response = self.attempt(self.user.email)
        self.assertEqual(response.status_code, 429)
        payload = response.json()
        guard = self.account_guard()
        self.assertEqual(payload["code"], "login_locked")
        self.assertEqual(payload["scope"], LoginGuard.Scope.ACCOUNT)
        self.assertEqual(payload["locked_until"], guard.locked_until.isoformat())
        self.assertEqual(response["Retry-After"], str(payload["retry_after"]))
        self.assertAlmostEqual(payload["retry_after"], settings.LOGIN_LOCKOUT_MINUTES * 60, delta=2)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(guard.failures, settings.LOGIN_FAILURE_LIMIT)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])

        self.assertEqual(self.attempt(self.user.username, password="pw123456").status_code, 429)
        self.assertEqual(self.attempt(self.user.email).status_code, 429)
        self.assertEqual(len(mail.outbox), 1)

    def test_expired_lockout_starts_a_fresh_failure_window(self):
        guard = self.lock_account()
        LoginGuard.objects.filter(pk=guard.pk).update(locked_until=timezone.now() - timedelta(seconds=1))
        response = self.attempt(self.user.email)
        self.assertEqual(response.status_code, 401)
        guard.refresh_from_db()
        self.assertEqual(guard.failures, 1)
        self.assertIsNone(guard.locked_until)
        self.assertEqual(self.attempt(self.user.username, password="pw123456").status_code, 200)
        guard.refresh_from_db()
        self.assertEqual(guard.failures, 0)

    def test_success_resets_account_and_network_failure_counters(self):
        for _ in range(settings.LOGIN_FAILURE_LIMIT - 1):
            self.assertEqual(self.attempt(self.user.email).status_code, 401)
        self.assertEqual(self.attempt(self.user.username, password="pw123456").status_code, 200)
        self.assertEqual(self.account_guard().failures, 0)
        network = LoginGuard.objects.get(scope=LoginGuard.Scope.IP)
        self.assertEqual(network.failures, 0)
        self.assertIsNone(network.locked_until)

    @override_settings(LOGIN_IP_FAILURE_LIMIT=2)
    def test_network_lockout_blocks_a_correct_password_without_account_email(self):
        self.assertEqual(self.attempt("missing-one").status_code, 401)
        response = self.attempt("missing-two")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["scope"], LoginGuard.Scope.IP)
        self.assertEqual(self.attempt(self.user.email, password="pw123456").status_code, 429)
        self.assertFalse(LoginGuard.objects.filter(scope=LoginGuard.Scope.ACCOUNT, user=self.user).exists())
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(TRUSTED_PROXY_IPS={"10.0.0.1"})
    def test_forwarded_ip_is_used_only_from_a_trusted_proxy(self):
        from catalog.views import _client_ip

        trusted = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="203.0.113.8, 10.0.0.1")
        untrusted = RequestFactory().get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_FORWARDED_FOR="203.0.113.9")
        self.assertEqual(_client_ip(trusted), "203.0.113.8")
        self.assertEqual(_client_ip(untrusted), "127.0.0.1")

    def test_unverified_account_can_use_username_without_counting_a_failure(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        EmailVerification.objects.create(
            user=self.user,
            code_hash="",
            expires_at=timezone.now() + timedelta(minutes=10),
        )
        response = self.attempt(self.user.username, password="pw123456")
        self.assertEqual(response.status_code, 403)
        self.assertTrue(response.json()["needs_verification"])
        self.assertEqual(response.json()["email"], self.user.email)
        self.assertFalse(LoginGuard.objects.filter(scope=LoginGuard.Scope.ACCOUNT, user=self.user).exists())

    def test_admin_action_unlocks_a_guard(self):
        guard = self.lock_account()
        staff = User.objects.create_user(username="staff", is_staff=True, password="pw123456")
        request = RequestFactory().post("/admin/")
        request.user = staff
        request.session = {}
        request._messages = FallbackStorage(request)
        model_admin = admin.site._registry[LoginGuard]
        model_admin.unlock_selected(request, LoginGuard.objects.filter(pk=guard.pk))
        guard.refresh_from_db()
        self.assertEqual(guard.failures, 0)
        self.assertIsNone(guard.locked_until)


class RememberMeFlowTests(SessionAssertionsMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user(email="remember@example.com")

    def sign_in(self, client=None):
        return post_json(client or self.client, "/api/auth/login/", {
            "email": self.user.email, "password": "pw123456", "remember": True,
        })

    def test_valid_legacy_cookie_cannot_restore_a_session(self):
        validator = "legacy-validator"
        token = RememberToken.objects.create(
            selector="legacy-site", validator_hash=sha256(validator.encode()).hexdigest(),
            user=self.user, scope="site", expires_at=timezone.now() + timedelta(days=30),
        )
        fresh = Client()
        fresh.cookies["remember_me"] = f"{token.selector}.{validator}"
        for _ in range(2):
            response = fresh.get("/api/auth/me/")
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.json()["user"])
        self.assertFalse("_auth_user_id" in fresh.session)

    def test_logout_deletes_session_and_old_key_cannot_be_replayed(self):
        self.assertEqual(self.sign_in().status_code, 200)
        key = self.client.session.session_key
        self.assertTrue(Session.objects.filter(session_key=key).exists())
        self.assertEqual(self.client.post("/api/auth/logout/").status_code, 200)
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        replay = Client()
        replay.cookies[settings.SESSION_COOKIE_NAME] = key
        self.assertIsNone(replay.get("/api/auth/me/").json()["user"])

    def test_device_revoke_invalidates_other_remembered_session(self):
        other = Client()
        self.assertEqual(self.sign_in().status_code, 200)
        self.assertEqual(self.sign_in(other).status_code, 200)
        other_key = other.session.session_key
        other.get("/api/auth/me/")
        device = UserDevice.objects.get(user=self.user, session_key=other_key)
        self.assertEqual(self.client.post(f"/api/auth/devices/{device.pk}/revoke/").status_code, 200)
        self.assertFalse(Session.objects.filter(session_key=other_key).exists())
        self.assertIsNone(other.get("/api/auth/me/").json()["user"])
        self.assertEqual(self.client.get("/api/auth/me/").json()["user"]["email"], self.user.email)

    def test_sensitive_action_requires_recent_password(self):
        self.assertEqual(self.sign_in().status_code, 200)
        payload = {"name": "New Name", "email": self.user.email}
        self.assertEqual(post_json(self.client, "/api/profile/", payload).status_code, 200)
        session = self.client.session
        session["fena_password_at"] = timezone.now().timestamp() - 21 * 60
        session.save()
        self.assertEqual(self.client.get("/api/auth/me/").json()["user"]["email"], self.user.email)
        denied = post_json(self.client, "/api/profile/", payload)
        self.assertEqual(denied.status_code, 403)
        self.assertTrue(denied.json()["reauth"])
        self.assertEqual(post_json(self.client, "/api/auth/reauth/", {"password": "wrong-one"}).status_code, 403)
        self.assertEqual(post_json(self.client, "/api/profile/", payload).status_code, 403)
        self.assertEqual(post_json(self.client, "/api/auth/reauth/", {"password": "pw123456"}).status_code, 200)
        self.assertAlmostEqual(self.client.session["fena_password_at"], timezone.now().timestamp(), delta=10)
        self.assertEqual(post_json(self.client, "/api/profile/", payload).status_code, 200)

    def test_password_reset_invalidates_other_sessions_on_next_request(self):
        other = Client()
        self.assertEqual(self.sign_in().status_code, 200)
        self.assertEqual(self.sign_in(other).status_code, 200)
        keys = (self.client.session.session_key, other.session.session_key)
        self.user.refresh_from_db()
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)
        response = post_json(Client(), "/api/auth/password-reset-confirm/", {
            "uid": uid, "token": token, "password": "newpw123456",
        })
        self.assertEqual(response.status_code, 200)
        for client, key in zip((self.client, other), keys):
            response = client.get("/api/auth/me/")
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.json()["user"])
            self.assertFalse(Session.objects.filter(session_key=key).exists())


class AdminRememberTests(SessionAssertionsMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.staff = User.objects.create_superuser("boss2@example.com", "boss2@example.com", "pw123456")

    def admin_login(self, remember=True, client=None):
        data = {"username": self.staff.username, "password": "pw123456", "next": "/admin/"}
        if remember:
            data["remember_me"] = "1"
        return (client or self.client).post("/admin/login/", data)

    def test_admin_short_and_remembered_sessions_have_sliding_expiry(self):
        for remembered, age in ((False, self.SHORT_AGE), (True, self.REMEMBER_AGE)):
            with self.subTest(remembered=remembered):
                self.client = Client()
                response = self.admin_login(remembered)
                self.assertEqual(response.status_code, 302)
                key = self.client.cookies["admin_sessionid"].value
                self.assert_cookie_age(response, "admin_sessionid", remembered)
                self.assert_expiry_near(key, age)
                if remembered:
                    self.assertAlmostEqual(SessionStore(session_key=key)["fena_password_at"], timezone.now().timestamp(), delta=10)
                self.assertNotIn("admin_remember_me", response.cookies)
                self.assertFalse(RememberToken.objects.exists())
                refreshed = self.assert_sliding(self.client, key, "/admin/", age, "admin_sessionid")
                self.assert_cookie_age(refreshed, "admin_sessionid", remembered)

    def test_expired_admin_session_is_not_authenticated(self):
        for remembered in (False, True):
            with self.subTest(remembered=remembered):
                self.client = Client()
                self.admin_login(remembered)
                key = self.client.cookies["admin_sessionid"].value
                Session.objects.filter(session_key=key).update(expire_date=timezone.now() - timedelta(seconds=1))
                response = self.client.get("/admin/")
                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/login/", response["Location"])

    def test_legacy_admin_cookie_cannot_restore_session(self):
        validator = "legacy-admin-validator"
        token = RememberToken.objects.create(
            selector="legacy-admin", validator_hash=sha256(validator.encode()).hexdigest(),
            user=self.staff, scope="admin", expires_at=timezone.now() + timedelta(days=30),
        )
        fresh = Client()
        fresh.cookies["admin_remember_me"] = f"{token.selector}.{validator}"
        response = fresh.get("/admin/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response["Location"])

    def test_remembered_admin_requires_recent_password_for_unsafe_requests(self):
        self.admin_login()
        key = self.client.cookies["admin_sessionid"].value
        session = SessionStore(session_key=key)
        session["fena_password_at"] = timezone.now().timestamp() - 21 * 60
        session.save()
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        target = "/admin/catalog/subscription/grant/"
        blocked = self.client.post(target, {"user": self.staff.pk, "duration": 1, "unit": "weeks"})
        self.assertEqual(blocked.status_code, 302)
        parsed = urlparse(blocked["Location"])
        self.assertEqual(parsed.path, "/admin/login/")
        self.assertEqual(parse_qs(parsed.query), {"reauth": ["1"], "next": [target]})
        login_page = self.client.get(blocked["Location"])
        self.assertContains(login_page, 'id="id_remember_me" value="1" checked')
        forged_page = Client().get("/admin/login/?reauth=1&remember=1")
        self.assertNotContains(forged_page, 'id="id_remember_me" value="1" checked')
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.assertEqual(self.client.get("/admin/").status_code, 302)
        self.assertFalse(self.staff.subscriptions.exists())
        self.assertEqual(self.admin_login().status_code, 302)
        allowed = self.client.post(target, {"user": self.staff.pk, "duration": 1, "unit": "weeks"})
        self.assertEqual(allowed.status_code, 302)
        self.assertTrue(self.staff.subscriptions.exists())

    def test_stale_admin_logout_and_login_are_exempt_from_step_up(self):
        self.admin_login()
        key = self.client.cookies["admin_sessionid"].value
        session = SessionStore(session_key=key)
        session["fena_password_at"] = timezone.now().timestamp() - 21 * 60
        session.save()
        response = self.client.post("/admin/logout/")
        self.assertNotIn("reauth=1", response.get("Location", ""))
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.assertEqual(self.admin_login().status_code, 302)
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_admin_login_page_offers_remember_me_and_reauth_notice(self):
        page = self.client.get("/admin/login/")
        self.assertContains(page, 'name="remember_me"')
        self.assertContains(self.client.get("/admin/login/?reauth=1"), "enter your password again")

    def test_password_change_invalidates_other_admin_and_site_sessions(self):
        self.admin_login()
        other = Client()
        self.admin_login(client=other)
        site = Client()
        self.assertEqual(post_json(site, "/api/auth/login/", {
            "email": self.staff.email, "password": "pw123456", "remember": True,
        }).status_code, 200)
        other_key = other.cookies["admin_sessionid"].value
        site_key = site.session.session_key
        changed = self.client.post("/admin/password_change/", {
            "old_password": "pw123456", "new_password1": "BrandNew99x", "new_password2": "BrandNew99x",
        })
        self.assertEqual(changed.status_code, 302)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password("BrandNew99x"))
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertEqual(other.get("/admin/").status_code, 302)
        self.assertIsNone(site.get("/api/auth/me/").json()["user"])
        self.assertFalse(Session.objects.filter(session_key__in=[other_key, site_key]).exists())

    def test_remembered_site_and_admin_logout_are_independent(self):
        viewer = make_user(email="site-viewer@example.com")
        for logout_admin in (True, False):
            with self.subTest(logout_admin=logout_admin):
                self.client = Client()
                self.assertEqual(post_json(self.client, "/api/auth/login/", {
                    "email": viewer.email, "password": "pw123456", "remember": True,
                }).status_code, 200)
                self.admin_login()
                site_key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
                admin_key = self.client.cookies["admin_sessionid"].value
                self.assertNotEqual(site_key, admin_key)
                self.assert_expiry_near(site_key, self.REMEMBER_AGE)
                self.assert_expiry_near(admin_key, self.REMEMBER_AGE)
                if logout_admin:
                    self.client.post("/admin/logout/")
                    self.assertFalse(Session.objects.filter(session_key=admin_key).exists())
                    self.assertTrue(Session.objects.filter(session_key=site_key).exists())
                    self.assertEqual(self.client.get("/api/auth/me/").json()["user"]["email"], viewer.email)
                    self.assertEqual(self.client.get("/admin/").status_code, 302)
                else:
                    self.client.post("/api/auth/logout/")
                    self.assertFalse(Session.objects.filter(session_key=site_key).exists())
                    self.assertTrue(Session.objects.filter(session_key=admin_key).exists())
                    self.assertIsNone(self.client.get("/api/auth/me/").json()["user"])
                    self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_staff_viewing_access_ignores_subscription_but_not_expired_session(self):
        movie = Movie.objects.create(
            slug="staff-access", title="Staff Access", year=2024, runtime="1h", description="d",
            genres=["Drama"], is_published=True, bunny_video_id="vid",
            bunny_library_id="lib", stream_status=Movie.StreamStatus.READY,
        )
        self.assertEqual(post_json(self.client, "/api/auth/login/", {
            "email": self.staff.email, "password": "pw123456", "remember": True,
        }).status_code, 200)
        self.assertFalse(self.staff.subscriptions.exists())
        self.assertEqual(self.client.get(f"/api/movies/{movie.slug}/").status_code, 200)
        Subscription.objects.create(
            user=self.staff, status=Subscription.Status.EXPIRED,
            started_at=timezone.now() - timedelta(days=60), expires_at=timezone.now() - timedelta(days=30),
        )
        self.assertEqual(self.client.get(f"/api/movies/{movie.slug}/").status_code, 200)
        key = self.client.session.session_key
        Session.objects.filter(session_key=key).update(expire_date=timezone.now() - timedelta(seconds=1))
        self.assertNotEqual(self.client.get(f"/api/movies/{movie.slug}/").status_code, 200)


class PaywallTests(TestCase):
    def setUp(self):
        self.movie = Movie.objects.create(
            slug="demo", title="Demo", year=2024, runtime="1h", description="d",
            genres=["Action"], is_published=True, bunny_video_id="vid",
            bunny_library_id="lib", stream_status=Movie.StreamStatus.READY,
        )
        self.user = make_user()

    def test_detail_paywalled_without_access(self):
        self.client.force_login(self.user)
        resp = self.client.get(f"/api/movies/{self.movie.slug}/")
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(resp.json()["paywall"])

    def test_detail_unlocked_after_payment(self):
        plan = make_plan()
        payment = Payment.objects.create(
            user=self.user, plan=plan, amount=Decimal("5.00"),
            merchant_reference="m", status=Payment.Status.COMPLETE,
        )
        payment.grant_access()
        self.client.force_login(self.user)
        resp = self.client.get(f"/api/movies/{self.movie.slug}/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("embed_url", resp.json())

    def test_list_requires_login(self):
        self.assertEqual(self.client.get("/api/movies/").status_code, 302)

    def test_list_hides_stream_from_non_subscribers(self):
        self.client.force_login(self.user)
        resp = self.client.get("/api/movies/")
        item = next(m for m in resp.json() if m["id"] == "demo")
        self.assertTrue(item["locked"])
        self.assertIsNone(item["embed_url"])


# --------------------------------------------------------------------------- #
# Plan downloads
# --------------------------------------------------------------------------- #
@override_settings(BUNNY_CDN_HOSTNAME="vz-test.b-cdn.net")
class DownloadTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.plan = make_plan(downloads=True, download_limit=2)
        Subscription.grant(self.user, 30, plan=self.plan)
        self.movie = self.make_movie("demo", "Demo", "vid-1")
        self.client.force_login(self.user)

    def make_movie(self, slug, title, video_id, kind=Movie.Kind.MOVIE):
        return Movie.objects.create(
            slug=slug, title=title, year=2024, runtime="1h", description="d",
            genres=["Action"], is_published=True, kind=kind, bunny_video_id=video_id,
            bunny_library_id="lib", stream_status=Movie.StreamStatus.READY,
        )

    def test_detail_publishes_allowance_but_not_the_url(self):
        body = self.client.get(f"/api/movies/{self.movie.slug}/").json()
        self.assertEqual(
            body["download"],
            {"enabled": True, "limit": 2, "used": 0, "remaining": 2, "allowed": True, "available": True},
        )
        self.assertNotIn("play_720p.mp4", str(body))

    def test_download_returns_mp4_and_counts_a_title_once(self):
        url = f"/api/movies/{self.movie.slug}/download/"
        first = post_json(self.client, url, {})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["url"], "https://vz-test.b-cdn.net/vid-1/play_720p.mp4")
        self.assertEqual(first.json()["download"]["used"], 1)
        again = post_json(self.client, url, {})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["download"]["used"], 1)
        self.assertEqual(MovieDownload.objects.count(), 1)

    def test_limit_blocks_new_titles_but_not_redownloads(self):
        second = self.make_movie("second", "Second", "vid-2")
        third = self.make_movie("third", "Third", "vid-3")
        self.assertEqual(post_json(self.client, f"/api/movies/{self.movie.slug}/download/", {}).status_code, 200)
        self.assertEqual(post_json(self.client, f"/api/movies/{second.slug}/download/", {}).status_code, 200)
        blocked = post_json(self.client, f"/api/movies/{third.slug}/download/", {})
        self.assertEqual(blocked.status_code, 403)
        self.assertIn("2 downloads", blocked.json()["error"])
        self.assertEqual(MovieDownload.objects.count(), 2)
        again = post_json(self.client, f"/api/movies/{self.movie.slug}/download/", {})
        self.assertEqual(again.status_code, 200)

    def test_plan_without_downloads_is_refused(self):
        plain = make_plan(code="plain", download_limit=5)
        user = make_user("plain@example.com")
        Subscription.grant(user, 30, plan=plain)
        self.client.force_login(user)
        body = self.client.get(f"/api/movies/{self.movie.slug}/").json()
        self.assertFalse(body["download"]["enabled"])
        resp = post_json(self.client, f"/api/movies/{self.movie.slug}/download/", {})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(MovieDownload.objects.count(), 0)

    def test_series_have_no_download_even_on_a_download_plan(self):
        series = self.make_movie("series", "Series", "vid-series", kind=Movie.Kind.SERIES)
        body = self.client.get(f"/api/movies/{series.slug}/").json()
        self.assertFalse(body["download"]["available"])
        self.assertFalse(body["download"]["allowed"])
        resp = post_json(self.client, f"/api/movies/{series.slug}/download/", {})
        self.assertEqual(resp.status_code, 409)

    def test_quota_is_scoped_to_the_current_term(self):
        post_json(self.client, f"/api/movies/{self.movie.slug}/download/", {})
        Subscription.grant(self.user, 30, plan=self.plan)
        body = self.client.get(f"/api/movies/{self.movie.slug}/").json()
        self.assertEqual(body["download"]["used"], 0)
        self.assertEqual(body["download"]["remaining"], 2)


# --------------------------------------------------------------------------- #
# VJs and cast
# --------------------------------------------------------------------------- #
class VJApiTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.approved = VJ.objects.create(
            name="Ssalongo Voices",
            location="Kampala",
            languages=["Luganda", "English"],
            bio="Voicing films since 2019.",
            status=VJ.Status.APPROVED,
        )
        self.pending = VJ.objects.create(name="Pending VJ")
        self.movie = Movie.objects.create(
            slug="vj-film", title="VJ Film", year=2024, runtime="1h", description="d",
            genres=["Drama"], is_published=True, vj=self.approved,
        )
        CastMember.objects.create(movie=self.movie, name="Ada Nakato", role="Lead")

    def test_list_shows_only_approved_vjs(self):
        body = self.client.get("/api/vjs/").json()
        ids = [vj["id"] for vj in body]
        self.assertIn(self.approved.slug, ids)
        self.assertNotIn(self.pending.slug, ids)
        item = next(vj for vj in body if vj["id"] == self.approved.slug)
        self.assertEqual(item["movie_count"], 1)

    def test_detail_includes_published_movies(self):
        body = self.client.get(f"/api/vjs/{self.approved.slug}/").json()
        self.assertEqual(body["name"], "Ssalongo Voices")
        self.assertEqual([movie["id"] for movie in body["movies"]], ["vj-film"])

    def test_pending_vj_detail_is_hidden(self):
        self.assertEqual(self.client.get(f"/api/vjs/{self.pending.slug}/").status_code, 404)

    def test_movie_payload_carries_vj_credit_and_cast(self):
        self.client.force_login(self.user)
        body = self.client.get("/api/movies/").json()
        movie = next(item for item in body if item["id"] == "vj-film")
        self.assertEqual(movie["vj"]["name"], "Ssalongo Voices")
        # List payloads stay lean; cast is only serialized for the detail view.
        self.assertNotIn("cast", movie)
        detail = self.movie.to_api()
        self.assertEqual(detail["cast"], [{"name": "Ada Nakato", "role": "Lead", "photo": ""}])

    def test_apply_requires_login(self):
        resp = post_json(self.client, "/api/vjs/apply/", {"name": "New Voice", "languages": ["Luganda"]})
        self.assertEqual(resp.status_code, 302)

    def test_apply_creates_pending_application(self):
        self.client.force_login(self.user)
        resp = post_json(
            self.client,
            "/api/vjs/apply/",
            {"name": "New Voice", "location": "Mbale", "languages": ["Luganda"], "bio": "Hello"},
        )
        self.assertEqual(resp.status_code, 201)
        application = VJ.objects.get(user=self.user)
        self.assertEqual(application.status, VJ.Status.PENDING)
        self.assertEqual(application.slug, "new-voice")
        self.assertEqual(application.languages, ["Luganda"])

    def test_apply_accepts_comma_separated_languages(self):
        self.client.force_login(self.user)
        resp = post_json(
            self.client, "/api/vjs/apply/", {"name": "New Voice", "languages": "Luganda, English"}
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(VJ.objects.get(user=self.user).languages, ["Luganda", "English"])

    def test_apply_rejects_bad_photo_url(self):
        self.client.force_login(self.user)
        resp = post_json(
            self.client,
            "/api/vjs/apply/",
            {"name": "New Voice", "languages": ["Luganda"], "photo": "javascript:alert(1)"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_approved_vj_cannot_reapply(self):
        approved_user = make_user(email="approved@example.com")
        VJ.objects.create(name="Approved", user=approved_user, status=VJ.Status.APPROVED)
        self.client.force_login(approved_user)
        resp = post_json(
            self.client, "/api/vjs/apply/", {"name": "Approved", "languages": ["Luganda"]}
        )
        self.assertEqual(resp.status_code, 409)

    def test_vj_me_returns_application_status(self):
        self.client.force_login(self.user)
        body = self.client.get("/api/vjs/me/").json()
        self.assertIsNone(body["vj"])
        VJ.objects.create(name="New Voice", user=self.user)
        body = self.client.get("/api/vjs/me/").json()
        self.assertEqual(body["vj"]["status"], VJ.Status.PENDING)


class VJPageTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.vj = VJ.objects.create(name="Ssalongo Voices", status=VJ.Status.APPROVED)

    def test_pages_require_login(self):
        for page in ("vjs.html", "vj.html", "become-a-vj.html"):
            with self.subTest(page=page):
                self.assertEqual(self.client.get(f"/{page}").status_code, 302)

    def test_pages_render_for_signed_in_users(self):
        self.client.force_login(self.user)
        for page in ("vjs.html", f"vj.html?id={self.vj.slug}", "become-a-vj.html"):
            with self.subTest(page=page):
                self.assertEqual(self.client.get(f"/{page}").status_code, 200)

    def test_unknown_page_still_404s(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/not-a-real-page.html").status_code, 404)


class NotFoundTests(SimpleTestCase):
    def test_page_uses_branded_404_template(self):
        with self.assertLogs("catalog.frontend", level="WARNING") as logs:
            response = self.client.get("/not-a-real-page.html")

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "404.html")
        self.assertContains(response, "Oops! This scene is missing.", status_code=404)
        self.assertContains(response, 'href="/"', status_code=404)
        self.assertContains(response, 'href="/movies.html"', status_code=404)
        self.assertContains(response, 'href="/contact.html"', status_code=404)
        self.assertContains(response, 'content="noindex"', status_code=404)
        self.assertContains(response, "style.css?v=62", status_code=404)
        self.assertNotContains(response, "SwidiMovies", status_code=404)
        self.assertNotContains(response, "#e50914", status_code=404)
        self.assertNotContains(response, "Page not found (404)", status_code=404)
        self.assertNotContains(response, "images.unsplash.com", status_code=404)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("/not-a-real-page.html", logs.output[0])

    def test_unknown_api_returns_json_404(self):
        with self.assertLogs("catalog.frontend", level="WARNING"):
            response = self.client.get(
                "/api/not-a-real-endpoint/",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(
            response.json(),
            {"error": "Not found.", "code": "not_found"},
        )
        self.assertIn("no-store", response["Cache-Control"])

    def test_unknown_legal_api_returns_json_404(self):
        with self.assertLogs("catalog.frontend", level="WARNING"):
            response = self.client.get("/api/legal/not-a-real-endpoint/")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "not_found")

    def test_api_root_returns_json_404(self):
        with self.assertLogs("catalog.frontend", level="WARNING"):
            response = self.client.get("/api")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response["Content-Type"], "application/json")

    def test_missing_page_does_not_reflect_script_payload(self):
        with self.assertLogs("catalog.frontend", level="WARNING"):
            response = self.client.get("/missing-%3Cscript%3Ealert(1)%3C/script%3E.html")

        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, "<script>alert(1)</script>", status_code=404)


# --------------------------------------------------------------------------- #
# Admin (guards the readonly-fieldset render + the re-check action)
# --------------------------------------------------------------------------- #
class AdminTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser("admin@example.com", "admin@example.com", "pw123456")
        self.plan = make_plan()
        self.user = make_user()
        self.sub = Subscription.objects.create(
            user=self.user, plan=self.plan, status=Subscription.Status.ACTIVE,
            started_at=timezone.now(), expires_at=timezone.now() + timezone.timedelta(days=30),
        )
        self.payment = Payment.objects.create(
            user=self.user, plan=self.plan, amount=Decimal("5.00"),
            merchant_reference="m", order_tracking_id="otid",
            status=Payment.Status.COMPLETE, subscription=self.sub,
        )
        # The admin keeps its own session cookie, so authenticate through its login.
        self.client.post(
            "/admin/login/",
            {"username": "admin@example.com", "password": "pw123456", "next": "/admin/"},
        )

    def test_subscription_change_form_renders(self):
        resp = self.client.get(f"/admin/catalog/subscription/{self.sub.pk}/change/")
        self.assertEqual(resp.status_code, 200)

    def test_grant_page_renders(self):
        resp = self.client.get("/admin/catalog/subscription/grant/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Grant viewing access")

    def test_grant_page_adds_weeks_of_access(self):
        target = make_user(email="viewer@example.com")
        resp = self.client.post(
            "/admin/catalog/subscription/grant/",
            {"user": target.pk, "duration": 2, "unit": "weeks", "plan": ""},
        )
        self.assertEqual(resp.status_code, 302)
        sub = target.subscriptions.get()
        self.assertEqual(sub.status, Subscription.Status.ACTIVE)
        self.assertAlmostEqual(sub.expires_at.date(), (timezone.now() + timezone.timedelta(days=14)).date())
        self.assertTrue(billing.has_access(target))

    def test_grant_page_month_counts_thirty_days(self):
        target = make_user(email="viewer@example.com")
        self.client.post(
            "/admin/catalog/subscription/grant/",
            {"user": target.pk, "duration": 1, "unit": "months", "plan": self.plan.pk},
        )
        sub = target.subscriptions.get()
        self.assertEqual(sub.plan, self.plan)
        self.assertAlmostEqual(sub.expires_at.date(), (timezone.now() + timezone.timedelta(days=30)).date())

    def test_grant_page_is_staff_only(self):
        resp = Client().get("/admin/catalog/subscription/grant/")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/admin/login/", resp["Location"])

    def test_payment_change_form_renders(self):
        resp = self.client.get(f"/admin/catalog/payment/{self.payment.pk}/change/")
        self.assertEqual(resp.status_code, 200)

    def test_vj_change_form_renders(self):
        vj = VJ.objects.create(name="Admin VJ", location="Kampala", languages=["Luganda"])
        resp = self.client.get(f"/admin/catalog/vj/{vj.pk}/change/")
        self.assertEqual(resp.status_code, 200)

    def test_movie_change_form_renders_with_cast_and_vj(self):
        vj = VJ.objects.create(name="Admin VJ")
        movie = Movie.objects.create(
            slug="admin-film", title="Admin Film", year=2024, runtime="1h",
            description="d", genres=["Drama"], vj=vj,
        )
        CastMember.objects.create(movie=movie, name="Ada Nakato", role="Lead")
        resp = self.client.get(f"/admin/catalog/movie/{movie.pk}/change/")
        self.assertEqual(resp.status_code, 200)

    def test_recheck_pesapal_action_updates_status(self):
        pending = Payment.objects.create(
            user=self.user, plan=self.plan, amount=Decimal("5.00"),
            merchant_reference="m2", order_tracking_id="otid-2", status=Payment.Status.PENDING,
        )
        request = RequestFactory().post("/admin/catalog/payment/")
        request.user = self.superuser
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        payment_admin = admin.site._registry[Payment]
        with mock.patch("catalog.pesapal.transaction_status", return_value={"payment_status_code": 1}):
            payment_admin.recheck_pesapal(request, Payment.objects.filter(pk=pending.pk))
        pending.refresh_from_db()
        self.assertEqual(pending.status, Payment.Status.COMPLETE)
        self.assertTrue(billing.has_access(self.user))


# --------------------------------------------------------------------------- #
# Admin sessions stay independent from site sessions
# --------------------------------------------------------------------------- #
class AdminSessionIsolationTests(TestCase):
    def setUp(self):
        self.viewer = make_user(email="viewer@example.com")
        self.staff = User.objects.create_superuser("boss@example.com", "boss@example.com", "pw123456")

    def sign_in_both(self):
        post_json(self.client, "/api/auth/login/", {"email": "viewer@example.com", "password": "pw123456"})
        self.client.post("/admin/login/", {"username": "boss@example.com", "password": "pw123456", "next": "/admin/"})

    def test_admin_uses_its_own_session_cookie(self):
        self.sign_in_both()
        self.assertIn("sessionid", self.client.cookies)
        self.assertIn("admin_sessionid", self.client.cookies)

    def test_site_logout_keeps_admin_signed_in(self):
        self.sign_in_both()
        self.client.post("/api/auth/logout/")
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)
        self.assertIsNone(self.client.get("/api/auth/me/").json()["user"])

    def test_admin_logout_keeps_site_signed_in(self):
        self.sign_in_both()
        self.client.post("/admin/logout/")
        self.assertEqual(self.client.get("/admin/").status_code, 302)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)


# --------------------------------------------------------------------------- #
# Watchlist
# --------------------------------------------------------------------------- #
class WatchlistApiTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.movie = Movie.objects.create(
            slug="save-me", title="Save Me", year=2024, runtime="1h", description="d",
            genres=["Drama"], is_published=True,
        )

    def test_requires_login(self):
        self.assertEqual(self.client.get("/api/watchlist/").status_code, 302)
        self.assertEqual(post_json(self.client, "/api/watchlist/add/", {"id": "save-me"}).status_code, 302)

    def test_add_list_and_remove(self):
        self.client.force_login(self.user)
        resp = post_json(self.client, "/api/watchlist/add/", {"id": "save-me"})
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(resp.json()["added"])

        # Saving the same title twice is idempotent.
        resp = post_json(self.client, "/api/watchlist/add/", {"id": "save-me"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["added"])

        body = self.client.get("/api/watchlist/").json()
        self.assertEqual([item["id"] for item in body], ["save-me"])

        resp = self.client.delete("/api/watchlist/save-me/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.client.get("/api/watchlist/").json(), [])

    def test_remove_missing_returns_404(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.delete("/api/watchlist/save-me/").status_code, 404)

    def test_unpublished_title_cannot_be_saved(self):
        hidden = Movie.objects.create(
            slug="hidden", title="Hidden", year=2024, runtime="1h", description="d",
            genres=["Drama"], is_published=False,
        )
        self.client.force_login(self.user)
        resp = post_json(self.client, "/api/watchlist/add/", {"id": hidden.slug})
        self.assertEqual(resp.status_code, 404)


# --------------------------------------------------------------------------- #
# Signed-in devices
# --------------------------------------------------------------------------- #
class DeviceTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.other = make_user(email="other@example.com")

    def test_middleware_records_todays_session(self):
        self.client.force_login(self.user)
        self.client.get("/api/referrals/")
        self.assertTrue(
            UserDevice.objects.filter(user=self.user, session_key=self.client.session.session_key).exists()
        )

    def test_list_requires_login_and_marks_current_device(self):
        self.assertEqual(self.client.get("/api/auth/devices/").status_code, 302)
        self.client.force_login(self.user)
        self.client.get("/api/referrals/")  # ensure the session row + device exist
        body = self.client.get("/api/auth/devices/").json()
        self.assertEqual(len(body), 1)
        self.assertTrue(body[0]["is_current"])

    def test_revoke_other_device(self):
        self.client.force_login(self.user)
        self.client.get("/api/referrals/")
        other_device = UserDevice.objects.create(user=self.user, session_key="old-session", name="Old phone")
        resp = self.client.post(f"/api/auth/devices/{other_device.pk}/revoke/")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(UserDevice.objects.filter(pk=other_device.pk).exists())

    def test_cannot_revoke_current_device(self):
        self.client.force_login(self.user)
        self.client.get("/api/referrals/")
        current = UserDevice.objects.get(session_key=self.client.session.session_key)
        resp = self.client.post(f"/api/auth/devices/{current.pk}/revoke/")
        self.assertEqual(resp.status_code, 400)

    def test_cannot_revoke_someone_elses_device(self):
        foreign = UserDevice.objects.create(user=self.other, session_key="foreign-session")
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(f"/api/auth/devices/{foreign.pk}/revoke/").status_code, 404)

    def test_logout_removes_device_row(self):
        self.client.force_login(self.user)
        self.client.get("/api/referrals/")
        key = self.client.session.session_key
        self.client.post("/api/auth/logout/")
        self.assertFalse(UserDevice.objects.filter(session_key=key).exists())

    def _spawn_signed_in_device(self, name, last_seen):
        store = SessionStore()
        store["_auth_user_id"] = str(self.user.pk)
        store["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
        store["_auth_user_hash"] = self.user.get_session_auth_hash()
        store.save()
        return UserDevice.objects.create(
            user=self.user, session_key=store.session_key, name=name, last_seen=last_seen
        )

    def test_sign_in_beyond_the_device_limit_ends_the_oldest_session(self):
        now = timezone.now()
        phones = [
            self._spawn_signed_in_device(f"Phone {i}", now - timedelta(days=5 - i))
            for i in range(settings.MAX_SIGNED_IN_DEVICES)
        ]
        self.client.force_login(self.user)
        self.client.get("/api/referrals/")

        self.assertEqual(
            UserDevice.objects.filter(user=self.user).count(), settings.MAX_SIGNED_IN_DEVICES
        )
        self.assertFalse(UserDevice.objects.filter(pk=phones[0].pk).exists())
        self.assertFalse(Session.objects.filter(session_key=phones[0].session_key).exists())
        self.assertTrue(
            UserDevice.objects.filter(session_key=self.client.session.session_key).exists()
        )

    def test_five_devices_can_stay_signed_in(self):
        now = timezone.now()
        for i in range(settings.MAX_SIGNED_IN_DEVICES - 1):
            self._spawn_signed_in_device(f"Phone {i}", now - timedelta(days=4 - i))
        self.client.force_login(self.user)
        self.client.get("/api/referrals/")

        self.assertEqual(
            UserDevice.objects.filter(user=self.user).count(), settings.MAX_SIGNED_IN_DEVICES
        )
        self.assertEqual(Session.objects.filter(expire_date__gt=now).count(), settings.MAX_SIGNED_IN_DEVICES)

    def test_login_endpoint_holds_the_limit(self):
        now = timezone.now()
        phones = [
            self._spawn_signed_in_device(f"Phone {i}", now - timedelta(days=5 - i))
            for i in range(settings.MAX_SIGNED_IN_DEVICES)
        ]
        resp = self.client.post(
            "/api/auth/login/",
            data=json.dumps({"email": self.user.email, "password": "pw123456"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            UserDevice.objects.filter(user=self.user).count(), settings.MAX_SIGNED_IN_DEVICES
        )
        self.assertFalse(UserDevice.objects.filter(pk=phones[0].pk).exists())


# --------------------------------------------------------------------------- #
# Referrals
# --------------------------------------------------------------------------- #
@override_settings(
    EMAIL_DNS_CHECK=False,
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "referral-tests"}},
)
class ReferralTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.inviter = make_user(email="inviter@example.com")
        self.profile = ReferralProfile.for_user(self.inviter)
        self.plan = make_plan(days=30)

    def _verify_latest_signup(self, ref):
        message = mail.outbox[-1]
        match = re.search(r"code is: (\d{6})", message.body)
        self.assertIsNotNone(match, message.body)
        response = post_json(
            self.client,
            "/api/auth/verify-email/",
            {"email": message.to[0], "code": match.group(1),
             "name": "Friend", "password": "pw123456", **registration_consent(), "ref": ref},
        )
        self.assertEqual(response.status_code, 200)
        return response

    def _invite(self, number, paid=True):
        invitee = make_user(email=f"invitee{number}@example.com")
        Referral.objects.create(inviter=self.inviter, invitee=invitee)
        if paid:
            payment = Payment.objects.create(
                user=invitee, plan=self.plan, amount=Decimal("5.00"),
                merchant_reference=f"ref-{number}", status=Payment.Status.COMPLETE,
            )
            payment.grant_access()
        return invitee

    def test_code_is_generated_and_unique(self):
        other = ReferralProfile.for_user(make_user(email="second@example.com"))
        self.assertEqual(len(self.profile.code), 8)
        self.assertNotEqual(self.profile.code, other.code)

    def test_signup_with_valid_code_records_referral(self):
        resp = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "Friend", "email": "friend@example.com", "password": "pw123456", **registration_consent(), "ref": self.profile.code.lower()},
        )
        self.assertEqual(resp.status_code, 202)
        self.assertFalse(User.objects.filter(email="friend@example.com").exists())
        self.assertFalse(Referral.objects.filter(invitee__email="friend@example.com").exists())
        self._verify_latest_signup(self.profile.code)
        self.assertTrue(
            Referral.objects.filter(inviter=self.inviter, invitee__email="friend@example.com").exists()
        )

    def test_signup_with_invalid_code_is_rejected(self):
        resp = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "Friend", "email": "friend@example.com", "password": "pw123456", **registration_consent(), "ref": "BADCODE1"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(User.objects.filter(email="friend@example.com").exists())

    def test_four_paid_invites_earn_nothing(self):
        for number in range(4):
            self._invite(number)
        self.assertFalse(self.inviter.subscriptions.filter(plan__isnull=True).exists())
        self.client.force_login(self.inviter)
        body = self.client.get("/api/referrals/").json()
        self.assertEqual(body["subscribed"], 4)
        self.assertEqual(body["rewards_earned"], 0)
        self.assertEqual(body["progress"], 4)

    def test_fifth_paid_invite_earns_a_free_month(self):
        for number in range(5):
            self._invite(number)
        reward = self.inviter.subscriptions.get(plan__isnull=True)
        self.assertEqual(reward.status, Subscription.Status.ACTIVE)
        self.assertAlmostEqual(
            reward.expires_at.date(), (timezone.now() + timezone.timedelta(days=30)).date()
        )
        referrals = Referral.objects.filter(inviter=self.inviter)
        self.assertEqual(referrals.filter(rewarded_at__isnull=False).count(), 5)

    def test_unpaid_invites_do_not_count(self):
        for number in range(5):
            self._invite(number, paid=False)
        self.assertFalse(self.inviter.subscriptions.filter(plan__isnull=True).exists())

    def test_reward_stacks_on_existing_subscription(self):
        Subscription.objects.create(
            user=self.inviter, plan=self.plan, status=Subscription.Status.ACTIVE,
            started_at=timezone.now(), expires_at=timezone.now() + timezone.timedelta(days=10),
        )
        for number in range(5):
            self._invite(number)
        reward = self.inviter.subscriptions.get(plan__isnull=True)
        self.assertAlmostEqual(
            reward.expires_at.date(), (timezone.now() + timezone.timedelta(days=40)).date()
        )

    def test_reward_requires_a_fresh_batch(self):
        for number in range(5):
            self._invite(number)
        self.assertEqual(self.inviter.subscriptions.filter(plan__isnull=True).count(), 1)
        self._invite(5)
        # The sixth paid invite starts a new batch; no second reward yet.
        self.assertEqual(self.inviter.subscriptions.filter(plan__isnull=True).count(), 1)
        for number in range(6, 10):
            self._invite(number)
        self.assertEqual(self.inviter.subscriptions.filter(plan__isnull=True).count(), 2)

    def test_referral_api_payload(self):
        for number in range(5):
            self._invite(number)
        self.client.force_login(self.inviter)
        body = self.client.get("/api/referrals/").json()
        self.assertEqual(body["code"], self.profile.code)
        self.assertEqual(body["invited"], 5)
        self.assertEqual(body["subscribed"], 5)
        self.assertEqual(body["rewards_earned"], 1)
        self.assertEqual(body["progress"], 0)
        self.assertEqual(body["required"], 5)
        self.assertEqual(body["reward_days"], 30)
        self.assertEqual(body["max_invites"], 20)
        self.assertEqual(body["remaining"], 15)
        self.assertFalse(body["limit_reached"])
        self.assertEqual(body["discount_percent"], 20)
        self.assertIn(f"ref={self.profile.code}", body["signup_url"])

    def test_invite_limit_blocks_signups(self):
        for number in range(20):
            Referral.objects.create(
                inviter=self.inviter, invitee=make_user(email=f"cap{number}@example.com")
            )
        resp = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "Friend", "email": "overlimit@example.com", "password": "pw123456", **registration_consent(), "ref": self.profile.code},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("20-friend limit", resp.json()["error"])
        self.assertFalse(User.objects.filter(email="overlimit@example.com").exists())

    def test_signup_still_allowed_just_below_limit(self):
        for number in range(19):
            Referral.objects.create(
                inviter=self.inviter, invitee=make_user(email=f"cap{number}@example.com")
            )
        resp = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "Friend", "email": "lastinvite@example.com", "password": "pw123456", **registration_consent(), "ref": self.profile.code},
        )
        self.assertEqual(resp.status_code, 202)
        self._verify_latest_signup(self.profile.code)
        self.assertEqual(Referral.objects.filter(inviter=self.inviter).count(), 20)

    def test_referred_invitee_sees_monthly_discount_offer(self):
        invitee = self._invite(0, paid=False)
        self.client.force_login(invitee)
        offer = self.client.get("/api/auth/me/").json()["user"]["invite_offer"]
        self.assertEqual(offer["percent"], 20)
        self.assertEqual(offer["plan"], "monthly")
        self.assertEqual(offer["price"], 4.0)
        self.assertEqual(offer["discount"], 1.0)

    def test_offer_disappears_after_first_paid_subscription(self):
        invitee = self._invite(0, paid=True)
        self.client.force_login(invitee)
        self.assertIsNone(self.client.get("/api/auth/me/").json()["user"]["invite_offer"])

    def test_offer_not_shown_to_people_who_were_not_invited(self):
        self.client.force_login(self.inviter)
        self.assertIsNone(self.client.get("/api/auth/me/").json()["user"]["invite_offer"])


class ImageUrlTests(TestCase):
    def make_movie(self, **extra):
        return Movie.objects.create(
            slug="img", title="Img", year=2024, runtime="1h", description="d",
            genres=["Drama"], **extra,
        )

    def test_poster_falls_back_to_url_when_file_missing(self):
        # Vercel: the DB row may reference a file uploaded elsewhere, but the
        # file doesn't exist on the server, so the external URL must win.
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            movie = self.make_movie(
                poster="https://cdn.example.com/p.jpg",
                poster_file="posters/missing.jpg",
            )
            self.assertEqual(movie.poster_url, "https://cdn.example.com/p.jpg")

    def test_poster_prefers_file_that_exists(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            target = Path(tmp) / "posters" / "p.jpg"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"img")
            movie = self.make_movie(
                poster="https://cdn.example.com/p.jpg",
                poster_file="posters/p.jpg",
            )
            self.assertEqual(movie.poster_url, "/media/posters/p.jpg")

    def test_backdrop_falls_back_to_url_too(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            movie = self.make_movie(backdrop="https://cdn.example.com/b.jpg")
            self.assertEqual(movie.backdrop_url, "https://cdn.example.com/b.jpg")

    def test_vj_photo_falls_back_to_url(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            vj = VJ.objects.create(
                name="VJ Test", slug="vj-test",
                photo="https://cdn.example.com/vj.jpg", photo_file="vjs/missing.jpg",
            )
            self.assertEqual(vj.photo_url, "https://cdn.example.com/vj.jpg")


# --------------------------------------------------------------------------- #
# Password reset
# --------------------------------------------------------------------------- #
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PasswordResetTests(TestCase):
    def setUp(self):
        self.client = Client(SERVER_NAME="127.0.0.1")
        self.user = make_user(email="reset@example.com", password="oldpass123")

    def request_reset(self, email="reset@example.com"):
        return post_json(self.client, "/api/auth/password-reset/", {"email": email})

    def link_parts(self):
        body = mail.outbox[0].body
        link = re.search(r"https?://\S+", body).group(0)
        query = parse_qs(urlparse(link).query)
        return query["uid"][0], query["token"][0]

    def confirm(self, uid, token, password):
        return post_json(
            self.client,
            "/api/auth/password-reset-confirm/",
            {"uid": uid, "token": token, "password": password},
        )

    def test_request_emails_a_reset_link(self):
        resp = self.request_reset()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["reset@example.com"])
        self.assertIn("/reset-password.html?", mail.outbox[0].body)

    def test_unknown_email_gets_identical_answer_and_no_mail(self):
        resp = self.request_reset("nobody@example.com")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        self.assertEqual(mail.outbox, [])

    def test_email_lookup_is_case_insensitive(self):
        resp = self.request_reset("RESET@Example.COM")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    def test_confirm_sets_new_password_and_allows_login(self):
        self.request_reset()
        uid, token = self.link_parts()
        resp = self.confirm(uid, token, "BrandNew99")
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("BrandNew99"))
        login = post_json(
            self.client, "/api/auth/login/", {"email": "reset@example.com", "password": "BrandNew99"}
        )
        self.assertEqual(login.status_code, 200)

    def test_link_is_single_use(self):
        self.request_reset()
        uid, token = self.link_parts()
        self.assertEqual(self.confirm(uid, token, "BrandNew99").status_code, 200)
        again = self.confirm(uid, token, "OtherPass99")
        self.assertEqual(again.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("BrandNew99"))

    def test_bad_token_leaves_password_untouched(self):
        self.request_reset()
        uid, _ = self.link_parts()
        resp = self.confirm(uid, "not-a-real-token", "BrandNew99")
        self.assertEqual(resp.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("oldpass123"))

    def test_short_password_is_rejected(self):
        self.request_reset()
        uid, token = self.link_parts()
        resp = self.confirm(uid, token, "abc")
        self.assertEqual(resp.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("oldpass123"))

    def test_smtp_failure_does_not_leak_or_500(self):
        with mock.patch("catalog.views.send_mail", side_effect=OSError("smtp unreachable")):
            resp = self.request_reset()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})

    @override_settings(SITE_URL="https://fenatulabe.com")
    def test_link_uses_site_url_when_set(self):
        self.request_reset()
        self.assertIn("https://fenatulabe.com/reset-password.html?", mail.outbox[0].body)

    def test_link_follows_request_host_when_site_url_empty(self):
        self.request_reset()
        self.assertIn("http://127.0.0.1/reset-password.html?", mail.outbox[0].body)


# --------------------------------------------------------------------------- #
# Admin password reset
# --------------------------------------------------------------------------- #
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AdminPasswordResetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = User.objects.create_superuser(
            "admin-reset@example.com", "admin-reset@example.com", "oldpass123"
        )

    def request_reset(self, email="admin-reset@example.com"):
        return self.client.post("/admin/password_reset/", {"email": email})

    def reset_link(self):
        return re.search(r"https?://\S+", mail.outbox[0].body).group(0)

    def use_link(self, client=None):
        client = client or self.client
        step = client.get(self.reset_link())
        self.assertEqual(step.status_code, 302)
        set_url = step["Location"]
        self.assertTrue(set_url.endswith("/set-password/"))
        return set_url

    def choose_password(self, set_url, password, client=None):
        client = client or self.client
        return client.post(
            set_url, {"new_password1": password, "new_password2": password}
        )

    def test_admin_login_page_links_to_the_reset_form(self):
        page = self.client.get("/admin/login/")
        self.assertContains(page, 'href="/admin/password_reset/"')

    def test_reset_form_is_public_and_branded(self):
        page = self.client.get("/admin/password_reset/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Reset your admin password")

    def test_only_staff_addresses_receive_a_link(self):
        make_user(email="viewer@example.com")
        self.request_reset("viewer@example.com")
        self.assertEqual(mail.outbox, [])

        self.request_reset()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["admin-reset@example.com"])
        self.assertIn("/admin/reset/", mail.outbox[0].body)
        self.assertIn("admin password", mail.outbox[0].subject)

    def test_unknown_address_gets_the_same_answer_and_no_mail(self):
        resp = self.request_reset("nobody@example.com")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/admin/password_reset/done/")
        self.assertEqual(mail.outbox, [])

    def test_link_uses_site_url_when_set(self):
        with override_settings(SITE_URL="https://fenatulabe.com"):
            self.request_reset()
        self.assertTrue(self.reset_link().startswith("https://fenatulabe.com/admin/reset/"))

    def test_link_follows_request_host_when_site_url_empty(self):
        self.request_reset()
        self.assertTrue(self.reset_link().startswith("http://testserver/admin/reset/"))

    def test_full_reset_flow_sets_a_new_password(self):
        self.request_reset()
        set_url = self.use_link()
        self.assertContains(self.client.get(set_url), "Choose a new password")

        done = self.choose_password(set_url, "BrandNew99x")
        self.assertEqual(done.status_code, 302)
        self.assertEqual(done["Location"], "/admin/login/?reset=1")
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password("BrandNew99x"))

        login = self.client.post(
            "/admin/login/",
            {
                "username": "admin-reset@example.com",
                "password": "BrandNew99x",
                "next": "/admin/",
            },
        )
        self.assertEqual(login.status_code, 302)
        self.assertEqual(login["Location"], "/admin/")

    def test_link_is_single_use(self):
        self.request_reset()
        link = self.reset_link()
        self.choose_password(self.use_link(), "BrandNew99x")

        again = self.client.get(link)
        self.assertEqual(again.status_code, 200)
        self.assertContains(again, "invalid or has expired")
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password("BrandNew99x"))

    def test_reset_invalidates_remembered_admin_and_site_sessions(self):
        admin_client = Client()
        login = admin_client.post("/admin/login/", {
            "username": self.staff.username, "password": "oldpass123",
            "next": "/admin/", "remember_me": "1",
        })
        self.assertEqual(login.status_code, 302)
        site = Client()
        self.assertEqual(post_json(site, "/api/auth/login/", {
            "email": self.staff.email, "password": "oldpass123", "remember": True,
        }).status_code, 200)
        admin_key = admin_client.cookies["admin_sessionid"].value
        site_key = site.session.session_key
        self.request_reset()
        self.assertEqual(self.choose_password(self.use_link(), "BrandNew99x").status_code, 302)
        self.assertEqual(admin_client.get("/admin/").status_code, 302)
        self.assertIsNone(site.get("/api/auth/me/").json()["user"])
        self.assertFalse(Session.objects.filter(session_key__in=[admin_key, site_key]).exists())

    def test_stale_remembered_admin_can_still_reset(self):
        login = self.client.post(
            "/admin/login/",
            {
                "username": "admin-reset@example.com",
                "password": "oldpass123",
                "next": "/admin/",
                "remember_me": "1",
            },
        )
        self.assertEqual(login.status_code, 302)
        key = self.client.cookies["admin_sessionid"].value
        session = SessionStore(session_key=key)
        session["fena_password_at"] = timezone.now().timestamp() - 21 * 60
        session.save()
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertEqual(self.client.get("/admin/password_reset/").status_code, 200)

        sent = self.client.post("/admin/password_reset/", {"email": "admin-reset@example.com"})
        self.assertEqual(sent.status_code, 302)
        self.assertEqual(sent["Location"], "/admin/password_reset/done/")

        set_url = self.use_link()
        done = self.choose_password(set_url, "BrandNew99x")
        self.assertEqual(done["Location"], "/admin/login/?reset=1")
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password("BrandNew99x"))

    def test_login_shows_the_reset_notice(self):
        page = self.client.get("/admin/login/?reset=1")
        self.assertContains(page, "password has been reset")


class AdminNavigationTests(TestCase):
    def test_top_bar_links_to_the_live_site_in_a_new_tab(self):
        User.objects.create_superuser("boss3@example.com", "boss3@example.com", "pw123456")
        self.client.post(
            "/admin/login/",
            {"username": "boss3@example.com", "password": "pw123456", "next": "/admin/"},
        )
        page = self.client.get("/admin/")
        self.assertContains(page, "View live site")
        self.assertContains(page, 'href="/" class="nav-link" target="_blank"')


class StreamURLTests(TestCase):
    """The custom player needs a direct HLS playlist; the iframe stays the fallback."""

    def setUp(self):
        self.movie = Movie.objects.create(
            slug="hls-film",
            title="HLS Film",
            year=2024,
            runtime="1h",
            description="d",
            genres=["Drama"],
            is_published=True,
            bunny_video_id="abc-123",
            bunny_library_id="42",
            stream_status=Movie.StreamStatus.READY,
        )

    @override_settings(BUNNY_CDN_HOSTNAME="vz-demo.b-cdn.net")
    def test_hls_url_points_at_the_pull_zone(self):
        self.assertEqual(self.movie.hls_url, "https://vz-demo.b-cdn.net/abc-123/playlist.m3u8")
        self.assertEqual(self.movie.to_api()["hls_url"], self.movie.hls_url)

    @override_settings(BUNNY_CDN_HOSTNAME="https://vz-demo.b-cdn.net/")
    def test_host_tolerates_scheme_and_trailing_slash(self):
        self.assertEqual(self.movie.hls_url, "https://vz-demo.b-cdn.net/abc-123/playlist.m3u8")

    @override_settings(BUNNY_CDN_HOSTNAME="")
    def test_no_direct_url_without_pull_zone(self):
        self.assertEqual(self.movie.hls_url, "")

    @override_settings(BUNNY_CDN_HOSTNAME="vz-demo.b-cdn.net")
    def test_unencoded_video_has_no_direct_url(self):
        self.movie.stream_status = Movie.StreamStatus.PROCESSING
        self.movie.save(update_fields=["stream_status"])
        self.assertEqual(self.movie.hls_url, "")

    @override_settings(BUNNY_CDN_HOSTNAME="vz-demo.b-cdn.net")
    def test_locked_catalogue_hides_every_stream_url(self):
        user = make_user(email="noaccess@example.com")
        self.client.force_login(user)
        body = self.client.get("/api/movies/").json()
        item = next(m for m in body if m["id"] == "hls-film")
        self.assertTrue(item["locked"])
        self.assertIsNone(item["embed_url"])
        self.assertIsNone(item["hls_url"])
