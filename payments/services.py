"""Payment provider adapters and verified state changes.

No browser-supplied status, currency, or amount is trusted. Provider webhooks
verify their signature and authoritative transaction state before fulfilling an
order.
"""
from __future__ import annotations

import json
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

from .models import Payment


class PaymentProviderError(Exception):
    pass


class PaymentProviderUnavailable(PaymentProviderError):
    """A provider request could not be completed and should be retried."""


class PaymentVerificationError(PaymentProviderError):
    """A provider response does not prove the local payment was settled."""


CLIENT_PAYMENT_PROVIDERS = frozenset({Payment.Provider.STRIPE, Payment.Provider.PAYSTACK})
# This is deliberately a simple provider-string -> currency-string mapping so
# checkout forms can reuse the same rule without duplicating it.
PROVIDER_CURRENCIES = {
    Payment.Provider.STRIPE.value: (
        Payment.Currency.GBP.value,
        Payment.Currency.EUR.value,
        Payment.Currency.USD.value,
    ),
    Payment.Provider.PAYSTACK.value: (Payment.Currency.USD.value,),
}


def _normalize_currency(currency):
    return str(currency or "").strip().upper()


def _order_currency(order):
    """Read the currency snapshot while retaining GBP compatibility for old rows."""

    return _normalize_currency(getattr(order, "currency", Payment.Currency.GBP)) or Payment.Currency.GBP


def _validate_provider_currency(provider, currency):
    if provider not in CLIENT_PAYMENT_PROVIDERS:
        raise PaymentProviderError("Choose Stripe or Paystack for an online payment.")
    if currency not in Payment.Currency.values:
        raise PaymentProviderError("Choose GBP, EUR, or USD for payment.")
    if currency not in PROVIDER_CURRENCIES[provider]:
        if provider == Payment.Provider.PAYSTACK:
            raise PaymentProviderError("Paystack supports USD payments only.")
        raise PaymentProviderError("Stripe supports GBP, EUR, and USD payments only.")


def _minor_units(amount):
    try:
        return int((Decimal(amount) * Decimal("100")).to_integral_exact())
    except Exception as exc:
        raise PaymentProviderError("Payment amount is invalid.") from exc


def create_payment(order, provider, currency=None):
    """Create or resume a hosted payment for the order's current quote.

    The currency is chosen before checkout and must match the order's pricing
    snapshot. This prevents a browser from sending one currency with an amount
    calculated for another.
    """

    requested_currency = _normalize_currency(currency) or _order_currency(order)
    _validate_provider_currency(provider, requested_currency)
    with transaction.atomic():
        locked_order = type(order).objects.select_for_update().select_related("client").get(pk=order.pk)
        order_currency = _order_currency(locked_order)
        if requested_currency != order_currency:
            raise PaymentProviderError("Payment currency must match the order currency.")
        if locked_order.payment_status != locked_order.PaymentStatus.PENDING or locked_order.status not in {
            locked_order.Status.DRAFT,
            locked_order.Status.PAYMENT_PENDING,
        }:
            raise PaymentProviderError("This order is not available for payment.")
        processing_payment = Payment.objects.filter(
            order=locked_order,
            status=Payment.Status.PROCESSING,
        ).order_by("-created_at").first()
        if processing_payment:
            # Checkout is order-scoped, not provider-scoped. A client must
            # resume an existing Stripe or Paystack handoff instead of opening
            # a second provider session. Retired-provider handoffs are never
            # resumed.
            if processing_payment.provider not in CLIENT_PAYMENT_PROVIDERS:
                raise PaymentProviderError("A legacy checkout is still processing. Contact an administrator for assistance.")
            if processing_payment.provider != provider or processing_payment.currency != requested_currency:
                raise PaymentProviderError("A payment checkout is already in progress for this order.")
            return processing_payment
        payment = Payment.objects.filter(
            order=locked_order,
            client=locked_order.client,
            provider=provider,
            currency=requested_currency,
            amount=locked_order.total_price,
            status__in=[Payment.Status.PENDING, Payment.Status.PROCESSING],
        ).order_by("-created_at").first()
        return payment or Payment.objects.create(
            order=locked_order,
            client=locked_order.client,
            provider=provider,
            amount=locked_order.total_price,
            currency=requested_currency,
        )


def confirm_verified_payment(payment_id, provider_reference, provider_payload=None):
    payment = Payment.objects.get(pk=payment_id)
    return payment.mark_succeeded(provider_reference, provider_payload)


def _stripe_checkout(payment, success_url, cancel_url):
    _validate_provider_currency(payment.provider, _normalize_currency(payment.currency))
    if not settings.STRIPE_SECRET_KEY:
        raise PaymentProviderError("Stripe is not configured.")
    try:
        import stripe
    except ImportError as exc:
        raise ImproperlyConfigured("Install the Stripe SDK to use Stripe checkout.") from exc

    stripe.api_key = settings.STRIPE_SECRET_KEY
    try:
        session = stripe.checkout.Session.create(
            mode="payment",
            success_url=success_url,
            cancel_url=cancel_url,
            customer_email=payment.client.email,
            client_reference_id=str(payment.pk),
            metadata={"payment_id": str(payment.pk), "order_number": payment.order.order_number},
            payment_intent_data={"metadata": {"payment_id": str(payment.pk), "order_number": payment.order.order_number}},
            line_items=[
                {
                    "price_data": {
                        "currency": payment.currency.lower(),
                        "unit_amount": _minor_units(payment.amount),
                        "product_data": {"name": f"Writing service order {payment.order.order_number}"},
                    },
                    "quantity": 1,
                }
            ],
        )
    except Exception as exc:
        raise PaymentProviderError("Unable to create the Stripe checkout session.") from exc
    payment.checkout_reference = session.id
    payment.checkout_url = session.url
    payment.status = Payment.Status.PROCESSING
    payment.save(update_fields=["checkout_reference", "checkout_url", "status", "updated_at"])
    return session.url


def _paystack_api_request(method, path, payload=None):
    """Call Paystack's server API without exposing the secret key to a browser."""

    if not settings.PAYSTACK_SECRET_KEY:
        raise PaymentProviderError("Paystack is not configured.")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(
        f"{settings.PAYSTACK_API_BASE_URL.rstrip('/')}{path}",
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
    )
    try:
        with urlopen(request, timeout=settings.PAYSTACK_API_TIMEOUT_SECONDS) as response:
            raw_response = response.read()
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise PaymentProviderUnavailable("Paystack is temporarily unavailable.") from exc
    try:
        response_data = json.loads(raw_response.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PaymentProviderUnavailable("Paystack returned an invalid response.") from exc
    if not isinstance(response_data, dict) or not response_data.get("status") or not isinstance(response_data.get("data"), dict):
        raise PaymentProviderUnavailable("Paystack did not accept the transaction.")
    return response_data["data"]


def _is_paystack_checkout_url(url):
    parsed = urlparse(str(url or ""))
    hostname = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (hostname == "paystack.com" or hostname.endswith(".paystack.com"))


def _paystack_checkout(payment, success_url, cancel_url):
    """Initialize a hosted Paystack checkout for the USD-only Paystack flow."""

    _ = cancel_url  # Paystack's redirect checkout accepts one callback URL.
    _validate_provider_currency(payment.provider, _normalize_currency(payment.currency))
    if payment.currency != Payment.Currency.USD:
        raise PaymentProviderError("Paystack supports USD payments only.")
    if payment.checkout_reference:
        raise PaymentProviderError("A Paystack checkout has already been initialized for this payment.")

    reference = f"payment-{payment.pk}"
    data = _paystack_api_request(
        "POST",
        "/transaction/initialize",
        {
            "email": payment.client.email,
            "amount": str(_minor_units(payment.amount)),
            "currency": Payment.Currency.USD,
            "reference": reference,
            "callback_url": success_url,
            "metadata": json.dumps({"payment_id": str(payment.pk), "order_number": payment.order.order_number}),
        },
    )
    checkout_url = data.get("authorization_url")
    if data.get("reference") != reference or not _is_paystack_checkout_url(checkout_url):
        raise PaymentProviderError("Paystack returned an invalid checkout session.")
    payment.checkout_reference = reference
    payment.checkout_url = checkout_url
    payment.status = Payment.Status.PROCESSING
    payment.save(update_fields=["checkout_reference", "checkout_url", "status", "updated_at"])
    return checkout_url


def verify_paystack_transaction(payment, reference):
    """Verify Paystack's authoritative transaction record for a local payment."""

    normalized_reference = str(reference or "").strip()
    if payment.provider != Payment.Provider.PAYSTACK:
        raise PaymentVerificationError("This payment was not created by Paystack.")
    if payment.currency != Payment.Currency.USD:
        raise PaymentVerificationError("Paystack payment currency is invalid.")
    if not normalized_reference or normalized_reference != payment.checkout_reference:
        raise PaymentVerificationError("Unknown Paystack payment reference.")

    data = _paystack_api_request("GET", f"/transaction/verify/{quote(normalized_reference, safe='')}")
    try:
        amount_matches = int(data.get("amount")) == _minor_units(payment.amount)
    except (TypeError, ValueError):
        amount_matches = False
    currency_matches = _normalize_currency(data.get("currency")) == Payment.Currency.USD
    reference_matches = str(data.get("reference") or "") == normalized_reference
    transaction_id = data.get("id")
    if data.get("status") != "success" or not amount_matches or not currency_matches or not reference_matches or transaction_id is None:
        raise PaymentVerificationError("Paystack payment verification failed.")
    return {
        "provider_reference": f"paystack:{transaction_id}",
        "provider_payload": {
            "transaction_id": str(transaction_id),
            "reference": normalized_reference,
            "channel": data.get("channel"),
        },
    }


def create_provider_checkout(payment, success_url, cancel_url):
    if payment.provider == Payment.Provider.STRIPE:
        return _stripe_checkout(payment, success_url, cancel_url)
    if payment.provider == Payment.Provider.PAYSTACK:
        return _paystack_checkout(payment, success_url, cancel_url)
    raise PaymentProviderError("Choose Stripe or Paystack for an online payment.")
