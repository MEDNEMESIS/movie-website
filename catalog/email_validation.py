"""Signup email checks: syntax, disposable domains and DNS/MX deliverability.

None of these can prove a mailbox exists. Only the OTP step does that, so this
module rejects the addresses that can never work and leaves ownership to the code.
"""

import logging
from functools import lru_cache
from pathlib import Path

import dns.exception
import dns.resolver
from django.conf import settings
from email_validator import EmailNotValidError, validate_email

logger = logging.getLogger(__name__)

BLOCKLIST_PATH = Path(__file__).resolve().parent / "data" / "disposable_email_domains.txt"
MX_TIMEOUT_SECONDS = 3.0


class EmailValidationError(Exception):
    """Carries a user-facing reason the address can't be accepted at signup."""


@lru_cache(maxsize=1)
def disposable_domains():
    try:
        with BLOCKLIST_PATH.open(encoding="utf-8") as handle:
            return frozenset(
                line.strip().lower().rstrip(".")
                for line in handle
                if line.strip() and not line.startswith("#")
            )
    except OSError:
        logger.exception("Disposable email blocklist missing at %s; continuing without it", BLOCKLIST_PATH)
        return frozenset()


def is_disposable(domain):
    """Match the domain and its parent domains against the blocklist."""
    labels = domain.lower().rstrip(".").split(".")
    domains = {".".join(labels[index:]) for index in range(len(labels) - 1)}
    return bool(domains & disposable_domains())


def domain_accepts_mail(domain):
    """True when the domain publishes a usable MX; DNS outages fail open."""
    resolver = dns.resolver.Resolver()
    resolver.lifetime = MX_TIMEOUT_SECONDS
    resolver.timeout = MX_TIMEOUT_SECONDS
    try:
        answers = resolver.resolve(domain, "MX")
    except dns.resolver.NXDOMAIN:
        return False
    except dns.resolver.NoAnswer:
        return False
    except (dns.resolver.NoNameservers, dns.resolver.LifetimeTimeout, dns.exception.DNSException) as exc:
        # A resolver problem is not proof the address is bad, so don't block signup.
        logger.warning("MX lookup for %s failed: %s", domain, exc)
        return True
    # RFC 7505 "null MX" (a single "." exchange) explicitly refuses all mail.
    return any(str(record.exchange).strip(".") for record in answers)


def validate_signup_email(raw):
    """Return the normalized address or raise EmailValidationError."""
    try:
        result = validate_email(raw, check_deliverability=False)
    except EmailNotValidError as exc:
        raise EmailValidationError(
            "Enter a valid email address, like you@example.com."
        ) from exc

    email = result.normalized.lower()
    domain = email.rsplit("@", 1)[1]
    if is_disposable(domain):
        raise EmailValidationError(
            "Disposable or temporary email addresses aren't allowed. Use an address you'll keep."
        )
    if settings.EMAIL_DNS_CHECK and not domain_accepts_mail(domain):
        raise EmailValidationError(
            "That email domain can't receive mail. Check the address or use another provider."
        )
    return email
