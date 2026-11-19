import requests
from django.conf import settings
from django.core.cache import cache


class PesapalError(Exception):
    pass


BASE_URLS = {
    "sandbox": "https://cybqa.pesapal.com/pesapalv3/api",
    "live": "https://pay.pesapal.com/v3/api",
}
_TOKEN_CACHE_KEY = "pesapal:access_token"


def _base_url():
    return BASE_URLS.get(settings.PESAPAL_ENV, BASE_URLS["sandbox"])


def _auth_headers():
    key = settings.PESAPAL_CONSUMER_KEY
    secret = settings.PESAPAL_CONSUMER_SECRET
    if not key or not secret:
        raise PesapalError("Set PESAPAL_CONSUMER_KEY and PESAPAL_CONSUMER_SECRET in your .env file.")
    cached = cache.get(_TOKEN_CACHE_KEY)
    if cached:
        token = cached
    else:
        response = requests.post(
            f"{_base_url()}/Auth/RequestToken",
            json={"consumer_key": key, "consumer_secret": secret},
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            timeout=30,
        )
        if response.status_code >= 400:
            raise PesapalError(f"Pesapal auth failed: {response.status_code} {response.text}")
        token = (response.json() or {}).get("token")
        if not token:
            raise PesapalError(f"Pesapal returned no access token: {response.text}")
        # Tokens are valid for about an hour; refresh well before that.
        cache.set(_TOKEN_CACHE_KEY, token, 45 * 60)
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }


def _json(response, action):
    if response.status_code >= 400:
        raise PesapalError(f"Pesapal {action} failed: {response.status_code} {response.text}")
    try:
        return response.json()
    except ValueError:
        raise PesapalError(f"Pesapal {action} returned invalid JSON: {response.text}")


def register_ipn(url, notification_type="GET"):
    """One-time setup per environment. Returns the payload containing ipn_id."""
    response = requests.post(
        f"{_base_url()}/URLSetup/RegisterIPN",
        json={"url": url, "ipn_notification_type": notification_type},
        headers=_auth_headers(),
        timeout=30,
    )
    data = _json(response, "IPN registration")
    if not data.get("ipn_id"):
        raise PesapalError(f"Pesapal did not return an ipn_id: {data}")
    return data


def submit_order(payment, user, callback_url, cancellation_url):
    """Create the order and get the hosted-checkout URL the payer is redirected to."""
    if not settings.PESAPAL_IPN_ID:
        raise PesapalError(
            "Set PESAPAL_IPN_ID in .env — run: python manage.py pesapal_register_ipn <your-public-ipn-url>"
        )
    payload = {
        "id": payment.merchant_reference,
        "currency": payment.currency,
        "amount": float(payment.amount),
        "description": f"Fena Tulabe — {payment.plan.name}",
        "callback_url": callback_url,
        "cancellation_url": cancellation_url,
        "notification_type": "GET",
        "ipn_notification_type": "GET",
        "notification_id": settings.PESAPAL_IPN_ID,
        "merchant_reference": payment.merchant_reference,
        "external_reference_number": payment.merchant_reference,
        "payment_method": "",
        "business_number": "",
        "name": user.get_full_name() or user.username,
        "first_name": user.first_name or (user.get_full_name() or user.username),
        "last_name": user.last_name or "",
        "email": user.email,
        "phone_number": "",
    }
    response = requests.post(
        f"{_base_url()}/Transactions/SubmitOrderRequest",
        json=payload,
        headers=_auth_headers(),
        timeout=60,
    )
    data = _json(response, "order submission")
    if not data.get("redirect_url") or not data.get("order_tracking_id"):
        raise PesapalError(f"Pesapal rejected the order: {data.get('error') or data}")
    return data


def transaction_status(order_tracking_id):
    response = requests.get(
        f"{_base_url()}/Transactions/GetTransactionStatus",
        params={"orderTrackingId": order_tracking_id},
        headers=_auth_headers(),
        timeout=30,
    )
    return _json(response, "status check")
