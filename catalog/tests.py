import json
import re
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.utils import timezone

from catalog import billing, pesapal
from catalog.models import (
    CastMember,
    EmailVerification,
    Movie,
    MovieDownload,
    Payment,
    Plan,
    Referral,
    ReferralProfile,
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


def make_user(email="buyer@example.com", password="pw123456", **kwargs):
    return User.objects.create_user(username=email, email=email, password=password, **kwargs)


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
            resp = post_json(self.client, self.url, {"plan": "monthly"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["redirect_url"], "https://pay/redirect")
        payment = Payment.objects.get(user=self.user)
        self.assertEqual(payment.order_tracking_id, "otid-9")
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(payment.amount, Decimal("5.00"))
        self.assertEqual(payment.discount_amount, Decimal("0.00"))
        # callback/cancellation URLs are absolute and point at our pages
        _, kwargs = submit.call_args
        self.assertTrue(kwargs["callback_url"].endswith("/payment-return.html"))
        self.assertTrue(kwargs["cancellation_url"].endswith("/plans.html"))

    def test_unknown_plan_404(self):
        resp = post_json(self.client, self.url, {"plan": "nope"})
        self.assertEqual(resp.status_code, 404)

    def test_pesapal_error_marks_payment_failed(self):
        with mock.patch("catalog.pesapal.submit_order", side_effect=pesapal.PesapalError("gateway down")):
            resp = post_json(self.client, self.url, {"plan": "monthly"})
        self.assertEqual(resp.status_code, 502)
        payment = Payment.objects.get(user=self.user)
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertIn("gateway down", payment.raw["error"])

    def test_account_without_email_is_rejected(self):
        no_email = User.objects.create_user(username="noemail", email="", password="pw123456")
        self.client.force_login(no_email)
        resp = post_json(self.client, self.url, {"plan": "monthly"})
        self.assertEqual(resp.status_code, 400)

    def _refer(self):
        return Referral.objects.create(inviter=make_user(email="inviter@example.com"), invitee=self.user)

    def _checkout(self, plan="monthly"):
        order = {"redirect_url": "https://pay/redirect", "order_tracking_id": "otid-discount"}
        with mock.patch("catalog.pesapal.submit_order", return_value=order):
            return post_json(self.client, self.url, {"plan": plan})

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

    def test_login_rejects_a_malformed_email(self):
        resp = post_json(
            self.client,
            "/api/auth/login/",
            {"email": "abc@gmail", "password": "pw123456"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("valid email", resp.json()["error"])


class EmailSignupValidationTests(TestCase):
    def setUp(self):
        cache.clear()

    def signup(self, email):
        return post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "New Viewer", "email": email, "password": "pw123456"},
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
        self.assertTrue(User.objects.filter(email="person@business.example").exists())


@override_settings(EMAIL_DNS_CHECK=False)
class EmailVerificationTests(TestCase):
    SIGNUP = "/api/auth/signup/"
    VERIFY = "/api/auth/verify-email/"

    def setUp(self):
        cache.clear()

    def signup(self, email="new@example.com", **extra):
        return post_json(
            self.client,
            self.SIGNUP,
            {"name": "New Viewer", "email": email, "password": "pw123456", **extra},
        )

    def code_from_last_mail(self):
        match = re.search(r"code is: (\d{6})", mail.outbox[-1].body)
        self.assertIsNotNone(match, mail.outbox[-1].body)
        return match.group(1)

    def verify(self, code=None, email="new@example.com"):
        return post_json(
            self.client,
            self.VERIFY,
            {"email": email, "code": code or self.code_from_last_mail()},
        )

    def test_signup_creates_an_inactive_account_and_emails_a_code(self):
        resp = self.signup()
        self.assertEqual(resp.status_code, 202)
        self.assertTrue(resp.json()["requires_verification"])
        user = User.objects.get(email="new@example.com")
        self.assertFalse(user.is_active)
        verification = user.email_verification
        self.assertTrue(verification.is_pending)
        code = self.code_from_last_mail()
        self.assertNotIn(code, verification.code_hash)
        self.assertFalse(user.subscriptions.exists())

    def test_correct_code_activates_the_account_and_starts_the_trial(self):
        self.signup()
        resp = self.verify()
        self.assertEqual(resp.status_code, 200)
        user = User.objects.get(email="new@example.com")
        self.assertTrue(user.is_active)
        self.assertTrue(user.subscriptions.exists())
        self.assertIsNotNone(user.email_verification.verified_at)

    def test_login_is_blocked_until_the_email_is_verified(self):
        self.signup()
        blocked = post_json(
            self.client, "/api/auth/login/", {"email": "new@example.com", "password": "pw123456"}
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertTrue(blocked.json()["needs_verification"])
        self.assertEqual(self.verify().status_code, 200)
        allowed = post_json(
            self.client, "/api/auth/login/", {"email": "new@example.com", "password": "pw123456"}
        )
        self.assertEqual(allowed.status_code, 200)

    def test_expired_code_does_not_activate_the_account(self):
        self.signup()
        code = self.code_from_last_mail()
        EmailVerification.objects.filter(user__email="new@example.com").update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        resp = self.verify(code)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("expired", resp.json()["error"])
        self.assertFalse(User.objects.get(email="new@example.com").is_active)

    def test_wrong_code_counts_attempts_and_locks_out(self):
        self.signup()
        actual = int(self.code_from_last_mail())
        wrong = f"{(actual + 1) % 1_000_000:06d}"
        last = None
        for _ in range(settings.EMAIL_OTP_MAX_ATTEMPTS):
            last = self.verify(wrong)
        self.assertEqual(last.status_code, 400)
        verification = EmailVerification.objects.get(user__email="new@example.com")
        self.assertEqual(verification.attempts, settings.EMAIL_OTP_MAX_ATTEMPTS)
        locked = self.verify(self.code_from_last_mail())
        self.assertEqual(locked.status_code, 429)
        self.assertFalse(User.objects.get(email="new@example.com").is_active)

    def test_resubmitting_signup_rotates_the_code(self):
        self.signup()
        old_code = self.code_from_last_mail()
        EmailVerification.objects.filter(user__email="new@example.com").update(
            created_at=timezone.now() - timedelta(minutes=5)
        )
        resp = self.signup()
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(User.objects.filter(email="new@example.com").count(), 1)
        self.assertEqual(EmailVerification.objects.filter(user__email="new@example.com").count(), 1)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.verify(old_code).status_code, 400)
        self.assertEqual(self.verify().status_code, 200)

    def test_immediate_resubmission_does_not_resend_another_email(self):
        self.signup()
        resp = self.signup()
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(len(mail.outbox), 1)

    def test_resend_endpoint_sends_a_fresh_code(self):
        self.signup()
        EmailVerification.objects.filter(user__email="new@example.com").update(
            created_at=timezone.now() - timedelta(minutes=5)
        )
        resp = post_json(
            self.client, "/api/auth/verify-email/resend/", {"email": "new@example.com"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.verify().status_code, 200)

    def test_resend_endpoint_is_generic_for_unknown_addresses(self):
        resp = post_json(
            self.client, "/api/auth/verify-email/resend/", {"email": "nobody@example.com"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        self.assertEqual(len(mail.outbox), 0)

    def test_referral_is_recorded_only_after_the_email_is_verified(self):
        inviter = make_user(email="inviter@example.com")
        profile = ReferralProfile.for_user(inviter)
        resp = self.signup(email="friend@example.com", ref=profile.code.lower())
        self.assertEqual(resp.status_code, 202)
        self.assertFalse(Referral.objects.filter(invitee__email="friend@example.com").exists())
        self.assertEqual(self.verify(email="friend@example.com").status_code, 200)
        self.assertTrue(
            Referral.objects.filter(inviter=inviter, invitee__email="friend@example.com").exists()
        )

    def test_password_reset_link_also_verifies_a_pending_signup(self):
        self.signup()
        post_json(self.client, "/api/auth/password-reset/", {"email": "new@example.com"})
        reset_mail = mail.outbox[-1]
        match = re.search(r"/reset-password\.html\?uid=([^&]+)&token=([^\s]+)", reset_mail.body)
        self.assertIsNotNone(match, reset_mail.body)
        resp = post_json(
            self.client,
            "/api/auth/password-reset-confirm/",
            {"uid": match.group(1), "token": match.group(2), "password": "newpw12345"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(User.objects.get(email="new@example.com").is_active)

    @override_settings(EMAIL_SIGNUP_RATE_PER_HOUR=2)
    def test_signup_is_rate_limited_per_network(self):
        self.assertEqual(self.signup(email="one@example.com").status_code, 202)
        self.assertEqual(self.signup(email="two@example.com").status_code, 202)
        self.assertEqual(self.signup(email="three@example.com").status_code, 429)



@override_settings(EMAIL_DNS_CHECK=False)
class SessionLifetimeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user(email="login@example.com")

    def login(self, **extra):
        return post_json(
            self.client,
            "/api/auth/login/",
            {"email": "login@example.com", "password": "pw123456", **extra},
        )

    def age_session(self, *, days=0, idle_minutes=0, remember=False):
        session = self.client.session
        now = timezone.now().timestamp()
        session["fena_login_at"] = now - days * 86400
        session["fena_last_seen"] = now - idle_minutes * 60
        session["fena_remember"] = remember
        session.save()

    def test_remember_me_keeps_the_session(self):
        self.assertEqual(self.login(remember=True).status_code, 200)
        session = self.client.session
        self.assertFalse(session.get_expire_at_browser_close())
        self.assertAlmostEqual(session.get_expiry_age(), settings.SESSION_REMEMBER_DAYS * 86400, delta=60)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)

    def test_without_remember_me_session_dies_with_browser(self):
        self.assertEqual(self.login(remember=False).status_code, 200)
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_missing_flag_behaves_like_unchecked(self):
        self.assertEqual(self.login().status_code, 200)
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_signup_does_not_start_a_session_before_verification(self):
        resp = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "New Viewer", "email": "new@example.com", "password": "pw123456"},
        )
        self.assertEqual(resp.status_code, 202)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertNotIn("fena_login_at", self.client.session)

    def test_idle_session_is_signed_out_with_401(self):
        self.login(remember=False)
        self.age_session(idle_minutes=settings.SESSION_IDLE_MINUTES + 1)
        resp = self.client.get("/api/auth/me/")
        self.assertEqual(resp.status_code, 401)
        self.assertTrue(resp.json()["expired"])
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_expired_page_redirects_to_login_with_next(self):
        self.login(remember=False)
        self.age_session(idle_minutes=settings.SESSION_IDLE_MINUTES + 1)
        resp = self.client.get("/watch.html?id=blue-hour")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login.html?expired=1&next=", resp["Location"])
        self.assertIn("%2Fwatch.html", resp["Location"])

    def test_session_within_idle_window_stays_signed_in(self):
        self.login(remember=False)
        self.age_session(idle_minutes=settings.SESSION_IDLE_MINUTES - 1)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)

    def test_remembered_session_ignores_the_idle_clock(self):
        self.login(remember=True)
        self.age_session(days=1, idle_minutes=settings.SESSION_IDLE_MINUTES + 60, remember=True)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)

    def test_non_remembered_session_hits_the_absolute_cap(self):
        self.login(remember=False)
        self.age_session(days=settings.SESSION_ABSOLUTE_DAYS + 1)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)

    def test_remembered_session_hits_its_absolute_cap(self):
        self.login(remember=True)
        self.age_session(days=settings.SESSION_REMEMBER_DAYS + 1, remember=True)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)

    def test_heartbeat_refreshes_the_idle_clock(self):
        self.login(remember=False)
        self.age_session(idle_minutes=5)
        self.assertEqual(self.client.post("/api/auth/session/touch/").status_code, 200)
        refreshed = self.client.session["fena_last_seen"]
        self.assertGreater(refreshed, timezone.now().timestamp() - 30)

    def test_playback_lease_pauses_the_idle_clock(self):
        self.login(remember=False)
        self.age_session(idle_minutes=settings.SESSION_IDLE_MINUTES + 5)
        session = self.client.session
        session["fena_watching_until"] = timezone.now().timestamp() + settings.WATCH_LEASE_SECONDS
        session.save()
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)

    def test_pausing_clears_the_playback_lease(self):
        self.login(remember=False)
        resp = post_json(self.client, "/api/auth/session/touch/", {"watching": True})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("fena_watching_until", self.client.session)
        post_json(self.client, "/api/auth/session/touch/", {"watching": False})
        self.assertNotIn("fena_watching_until", self.client.session)

    def test_playback_does_not_bypass_the_absolute_session_cap(self):
        self.login(remember=False)
        self.age_session(days=settings.SESSION_ABSOLUTE_DAYS + 1)
        session = self.client.session
        session["fena_watching_until"] = timezone.now().timestamp() + settings.WATCH_LEASE_SECONDS
        session.save()
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)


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
@override_settings(EMAIL_DNS_CHECK=False)
class ReferralTests(TestCase):
    def setUp(self):
        cache.clear()
        self.inviter = make_user(email="inviter@example.com")
        self.profile = ReferralProfile.for_user(self.inviter)
        self.plan = make_plan(days=30)

    def _verify_latest_signup(self):
        message = mail.outbox[-1]
        match = re.search(r"code is: (\d{6})", message.body)
        self.assertIsNotNone(match, message.body)
        return post_json(
            self.client,
            "/api/auth/verify-email/",
            {"email": message.to[0], "code": match.group(1)},
        )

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
            {"name": "Friend", "email": "friend@example.com", "password": "pw123456", "ref": self.profile.code.lower()},
        )
        self.assertEqual(resp.status_code, 202)
        invitee = User.objects.get(email="friend@example.com")
        self.assertFalse(Referral.objects.filter(inviter=self.inviter, invitee=invitee).exists())
        self._verify_latest_signup()
        self.assertTrue(Referral.objects.filter(inviter=self.inviter, invitee=invitee).exists())

    def test_signup_with_invalid_code_is_rejected(self):
        resp = post_json(
            self.client,
            "/api/auth/signup/",
            {"name": "Friend", "email": "friend@example.com", "password": "pw123456", "ref": "BADCODE1"},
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
            {"name": "Friend", "email": "overlimit@example.com", "password": "pw123456", "ref": self.profile.code},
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
            {"name": "Friend", "email": "lastinvite@example.com", "password": "pw123456", "ref": self.profile.code},
        )
        self.assertEqual(resp.status_code, 202)
        self._verify_latest_signup()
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
