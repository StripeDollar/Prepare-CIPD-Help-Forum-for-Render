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


class PaymentReferenceNotFound(PaymentVerificationError):
    """The provider has no transaction for this reference, so nothing was charged."""


# Outcomes of ``release_checkout``.
CHECKOUT_PAID = "paid"
CHECKOUT_CANCELLED = "cancelled"
CHECKOUT_STILL_OPEN = "still_open"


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


def configured_providers():
    """Hosted providers whose server credentials are present, in display order."""

    providers = []
    if settings.STRIPE_SECRET_KEY:
        providers.append(Payment.Provider.STRIPE.value)
    if settings.PAYSTACK_SECRET_KEY:
        providers.append(Payment.Provider.PAYSTACK.value)
    return providers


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
    """Record a verified settlement and tell the learner and administrators once."""

    from .notifications import send_payment_confirmation_once

    payment = Payment.objects.get(pk=payment_id)
    payment = payment.mark_succeeded(provider_reference, provider_payload)
    if payment.is_settled:
        send_payment_confirmation_once(payment)
    return payment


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
            # One provider session per local payment, even if the request is
            # retried after a network timeout.
            idempotency_key=f"cipd-payment-{payment.pk}-checkout",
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


def _stripe_module():
    if not settings.STRIPE_SECRET_KEY:
        raise PaymentProviderUnavailable("Stripe is not configured.")
    try:
        import stripe
    except ImportError as exc:  # pragma: no cover - dependency is pinned
        raise ImproperlyConfigured("Install the Stripe SDK to use Stripe checkout.") from exc
    stripe.api_key = settings.STRIPE_SECRET_KEY
    return stripe


def _session_value(session, key, default=None):
    try:
        return session.get(key, default)
    except AttributeError:
        return getattr(session, key, default)


def retrieve_stripe_session(session_id):
    stripe = _stripe_module()
    try:
        return stripe.checkout.Session.retrieve(session_id)
    except Exception as exc:
        raise PaymentProviderUnavailable("Stripe could not be reached.") from exc


def fulfill_stripe_session(session):
    """Settle the local payment for a paid Stripe Checkout Session.

    Shared by the webhook and the learner's return page, as Stripe recommends,
    and safe to call more than once. Returns ``(payment, newly_settled)``.
    Raises ``Payment.DoesNotExist`` for a session this site did not create and
    ``PaymentVerificationError`` when the session does not prove payment.
    """

    metadata = _session_value(session, "metadata") or {}
    try:
        payment_id = int(_session_value(metadata, "payment_id"))
    except (TypeError, ValueError) as exc:
        raise Payment.DoesNotExist("The session has no payment reference.") from exc
    payment = Payment.objects.select_related("order").get(
        pk=payment_id,
        provider=Payment.Provider.STRIPE,
        checkout_reference=_session_value(session, "id"),
    )
    amount_matches = _session_value(session, "amount_total") == _minor_units(payment.amount)
    currency_matches = str(_session_value(session, "currency", "") or "").upper() == payment.currency
    if _session_value(session, "payment_status") != "paid" or not amount_matches or not currency_matches:
        raise PaymentVerificationError("Stripe payment verification failed.")
    was_settled = payment.is_settled
    provider_reference = _session_value(session, "payment_intent") or _session_value(session, "id")
    payment = confirm_verified_payment(payment.pk, provider_reference, {"checkout_session": _session_value(session, "id")})
    return payment, not was_settled


def paystack_transaction(payment):
    """Return Paystack's record for this payment's reference."""

    if not payment.checkout_reference:
        raise PaymentReferenceNotFound("No Paystack checkout was opened.")
    try:
        return _paystack_api_request("GET", f"/transaction/verify/{quote(payment.checkout_reference, safe='')}")
    except PaymentProviderUnavailable as exc:
        cause = exc.__cause__
        if isinstance(cause, HTTPError) and cause.code in (400, 404):
            raise PaymentReferenceNotFound("Paystack has no transaction for this reference.") from exc
        raise


def release_checkout(payment, *, reason):
    """Close an open hosted checkout so the learner can pay again.

    The provider is always asked first. A checkout that was in fact paid is
    settled instead of cancelled, so a payment can never be lost by closing
    it. Returns CHECKOUT_PAID, CHECKOUT_CANCELLED or CHECKOUT_STILL_OPEN and
    raises ``PaymentProviderUnavailable`` when the provider cannot be reached.
    """

    payment.refresh_from_db()
    if payment.is_settled:
        return CHECKOUT_PAID
    if not payment.is_open:
        return CHECKOUT_CANCELLED
    if not payment.checkout_reference:
        # The provider session was never created, so nothing can be charged.
        payment.mark_cancelled(reason)
        return CHECKOUT_CANCELLED

    if payment.provider == Payment.Provider.STRIPE:
        session = retrieve_stripe_session(payment.checkout_reference)
        status = _session_value(session, "status")
        if status == "complete":
            if _session_value(session, "payment_status") == "paid":
                fulfill_stripe_session(session)
                return CHECKOUT_PAID
            # Delayed methods (for example bank debits) finish later by webhook.
            return CHECKOUT_STILL_OPEN
        if status == "open":
            try:
                _stripe_module().checkout.Session.expire(payment.checkout_reference)
            except Exception:
                # It may have been completed in the meantime: re-read it.
                session = retrieve_stripe_session(payment.checkout_reference)
                if _session_value(session, "status") == "complete":
                    if _session_value(session, "payment_status") == "paid":
                        fulfill_stripe_session(session)
                        return CHECKOUT_PAID
                    return CHECKOUT_STILL_OPEN
                if _session_value(session, "status") != "expired":
                    raise PaymentProviderUnavailable("Stripe could not close the checkout.")
        payment.mark_cancelled(reason)
        return CHECKOUT_CANCELLED

    if payment.provider == Payment.Provider.PAYSTACK:
        try:
            data = paystack_transaction(payment)
        except PaymentReferenceNotFound:
            payment.mark_cancelled(reason)
            return CHECKOUT_CANCELLED
        status = str(data.get("status") or "").lower()
        if status == "success":
            verification = verify_paystack_transaction(payment, payment.checkout_reference)
            confirm_verified_payment(payment.pk, verification["provider_reference"], verification["provider_payload"])
            return CHECKOUT_PAID
        if status in {"ongoing", "pending", "processing", "queued"}:
            return CHECKOUT_STILL_OPEN
        payment.mark_cancelled(reason)
        return CHECKOUT_CANCELLED

    raise PaymentProviderError("This checkout cannot be closed online. Contact an administrator.")


def create_provider_checkout(payment, success_url, cancel_url):
    if payment.provider == Payment.Provider.STRIPE:
        return _stripe_checkout(payment, success_url, cancel_url)
    if payment.provider == Payment.Provider.PAYSTACK:
        return _paystack_checkout(payment, success_url, cancel_url)
    raise PaymentProviderError("Choose Stripe or Paystack for an online payment.")
