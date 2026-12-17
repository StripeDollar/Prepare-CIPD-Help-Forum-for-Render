import csv
import logging
import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, models, transaction
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.context_processors import mark_area_alerts_read
from accounts.models import UserRole
from accounts.permissions import role_required
from audit.services import log_event
from orders.models import Order, PricingConfiguration, format_currency

from .forms import (
    CheckoutForm,
    InvoiceBusinessProfileForm,
    InvoiceForm,
    InvoiceLineItemFormSet,
    PaymentListFilterForm,
    PaymentNoticeConfirmForm,
    PaymentNoticeForm,
    PaymentNoticeRejectForm,
    PaymentReportFilterForm,
    RefundPaymentForm,
    WriterPayoutListFilterForm,
    WriterPayoutStatusForm,
)
from .models import (
    ExternalPaymentClaim,
    Invoice,
    InvoiceBusinessProfile,
    Payment,
    PaymentRefund,
    WriterPayout,
    amount_due_in_currency,
    totals_by_currency,
)
from .invoice_pdf import render_invoice_pdf
from .notifications import send_payment_confirmation_once
from .services import (
    CHECKOUT_CANCELLED,
    CHECKOUT_PAID,
    PaymentProviderError,
    PaymentProviderUnavailable,
    PaymentVerificationError,
    configured_providers,
    confirm_verified_payment,
    create_payment,
    create_provider_checkout,
    fulfill_stripe_session,
    release_checkout,
    retrieve_stripe_session,
    verify_paystack_transaction,
)

logger = logging.getLogger(__name__)


SETTLED_PAYMENT_STATUSES = [
    Payment.Status.SUCCEEDED,
    Payment.Status.PARTIALLY_REFUNDED,
    Payment.Status.REFUNDED,
]


def _payment_queryset_for(request):
    payments = Payment.objects.select_related("order", "client").prefetch_related("refunds", "refunds__recorded_by")
    if not request.user.is_administrator:
        payments = payments.filter(client=request.user)
    return payments


def _filter_by_date_range(queryset, field_name, cleaned_data):
    date_from = cleaned_data.get("date_from")
    date_to = cleaned_data.get("date_to")
    if date_from:
        queryset = queryset.filter(**{f"{field_name}__date__gte": date_from})
    if date_to:
        queryset = queryset.filter(**{f"{field_name}__date__lte": date_to})
    return queryset


def _get_accessible_payment(request, payment_id):
    return get_object_or_404(_payment_queryset_for(request), pk=payment_id)


def _csv_cell(value):
    """Prevent spreadsheet applications from interpreting exported data as a formula."""
    value = "" if value is None else str(value)
    return f"'{value}" if value.startswith(("=", "+", "-", "@")) else value


def _financial_currency_totals(payments, refunds):
    """Build separate financial totals; values in different currencies are never summed."""

    gross_amounts = {entry["currency"]: entry["amount"] for entry in totals_by_currency(payments)}
    refunded_amounts = {
        entry["currency"]: entry["amount"]
        for entry in totals_by_currency(refunds, currency_field="payment__currency")
    }
    return [
        {
            "currency": currency,
            "gross": gross_amounts.get(currency, Decimal("0.00")),
            "refunded": refunded_amounts.get(currency, Decimal("0.00")),
            "net": gross_amounts.get(currency, Decimal("0.00")) - refunded_amounts.get(currency, Decimal("0.00")),
            "display_gross": format_currency(gross_amounts.get(currency, Decimal("0.00")), currency),
            "display_refunded": format_currency(refunded_amounts.get(currency, Decimal("0.00")), currency),
            "display_net": format_currency(
                gross_amounts.get(currency, Decimal("0.00")) - refunded_amounts.get(currency, Decimal("0.00")),
                currency,
            ),
        }
        for currency in Payment.Currency.values
        if gross_amounts.get(currency) or refunded_amounts.get(currency)
    ]


def _settle_verified_paystack_payment(payment, reference):
    """Mark a Paystack payment settled only after an API verification succeeds."""

    verification = verify_paystack_transaction(payment, reference)
    was_succeeded = payment.status == Payment.Status.SUCCEEDED
    payment = confirm_verified_payment(
        payment.pk,
        verification["provider_reference"],
        verification["provider_payload"],
    )
    if not was_succeeded:
        send_payment_confirmation_once(payment)
    return payment


@role_required(UserRole.ADMIN, UserRole.CLIENT)
def payment_list(request):
    mark_area_alerts_read(request, "payments")
    payments = _payment_queryset_for(request)
    payment_filter_form = None
    unpaid_orders = Order.objects.none()
    if request.user.is_administrator:
        payment_filter_form = PaymentListFilterForm(request.GET)
        if payment_filter_form.is_valid():
            cleaned = payment_filter_form.cleaned_data
            if cleaned["order_number"]:
                payments = payments.filter(order__order_number__iexact=cleaned["order_number"].strip())
            if cleaned["client_email"]:
                payments = payments.filter(client__email__iexact=cleaned["client_email"])
            if cleaned["provider"]:
                payments = payments.filter(provider=cleaned["provider"])
            if cleaned["currency"]:
                payments = payments.filter(currency=cleaned["currency"])
            if cleaned["status"]:
                payments = payments.filter(status=cleaned["status"])
            payments = _filter_by_date_range(payments, "created_at", cleaned)
    elif request.user.role == UserRole.CLIENT:
        # A checkout record is created only after a provider is selected. Show
        # payment-pending orders here as well so a client can discover every
        # amount still due, including an order with no prior checkout attempt.
        unpaid_orders = (
            Order.objects.for_client(request.user)
            .filter(status__in=[Order.Status.DRAFT, Order.Status.PAYMENT_PENDING], payment_status=Order.PaymentStatus.PENDING)
            .exclude(payments__status=Payment.Status.PROCESSING)
            .select_related("course_level", "unit")
            .distinct()
        )
    payment_setup = None
    attention_count = 0
    if request.user.is_administrator:
        payment_setup = payment_setup_status()
        attention_count = Payment.objects.exclude(attention_reason="").filter(
            status__in=[Payment.Status.SUCCEEDED, Payment.Status.PARTIALLY_REFUNDED]
        ).count()
        if request.GET.get("attention") == "1":
            payments = payments.exclude(attention_reason="").filter(
                status__in=[Payment.Status.SUCCEEDED, Payment.Status.PARTIALLY_REFUNDED]
            )
    return render(
        request,
        "payments/payment_list.html",
        {
            "payments": payments,
            "payment_filter_form": payment_filter_form,
            "unpaid_orders": unpaid_orders,
            "payment_setup": payment_setup,
            "attention_count": attention_count,
        },
    )


def payment_setup_status():
    """Plain configuration checks shown to administrators (never the secrets)."""

    stripe_ready = bool(settings.STRIPE_SECRET_KEY)
    return [
        {
            "label": "Stripe card payments",
            "ok": stripe_ready,
            "detail": "Secret key set" if stripe_ready else "Add STRIPE_SECRET_KEY to enable GBP, EUR and USD card payments",
        },
        {
            "label": "Stripe webhook",
            "ok": bool(settings.STRIPE_WEBHOOK_SECRET),
            "detail": (
                "Signing secret set"
                if settings.STRIPE_WEBHOOK_SECRET
                else "Add STRIPE_WEBHOOK_SECRET so payments confirm even if the learner closes the page"
            ),
            "optional": not stripe_ready,
        },
        {
            "label": "Paystack (USD)",
            "ok": bool(settings.PAYSTACK_SECRET_KEY),
            "detail": "Secret key set" if settings.PAYSTACK_SECRET_KEY else "Optional: add PAYSTACK_SECRET_KEY",
            "optional": True,
        },
    ]


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def checkout(request, order_number):
    order = get_object_or_404(Order.objects.select_related("client"), order_number=order_number)
    if not request.user.is_administrator and order.client_id != request.user.pk:
        raise PermissionDenied("You cannot pay for this order.")
    if order.payment_status != Order.PaymentStatus.PENDING or order.status not in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}:
        messages.info(request, "This order is not available for payment.")
        return redirect("orders:detail", order_number=order.order_number)
    pending_notice = order.payment_claims.filter(status="submitted").first()
    if pending_notice:
        # Never take a second payment while support checks one made outside
        # the website. The learner can withdraw the notice to pay online.
        messages.info(
            request,
            "You told us you paid this order another way and we are checking it. Withdraw that notice if you would rather pay online.",
        )
        return redirect("payments:payment_notice_detail", claim_id=pending_notice.pk)
    if request.method == "GET" and request.GET.get("provider") == "cancelled":
        # The learner pressed back on the provider page. Close that checkout so
        # they can choose again straight away.
        open_checkout = Payment.objects.filter(order=order, client=request.user, status=Payment.Status.PROCESSING).first()
        if open_checkout and _release_for_learner(request, open_checkout) == CHECKOUT_PAID:
            return redirect("payments:detail", payment_id=open_checkout.pk)
        if open_checkout:
            messages.info(request, "Your previous checkout was closed. No payment was taken. You can choose a payment method again.")
        return redirect("payments:checkout", order_number=order.order_number)
    available_providers = configured_providers()
    form = CheckoutForm(
        request.POST or None,
        initial={"currency": order.currency},
        available_providers=available_providers,
    )
    open_checkout = Payment.objects.filter(order=order, status=Payment.Status.PROCESSING).order_by("-created_at").first()
    if request.method == "POST" and not available_providers:
        messages.error(request, "Online payment is not available right now. Please contact support to pay for this order.")
        return redirect("payments:checkout", order_number=order.order_number)
    if request.method == "POST" and form.is_valid():
        try:
            # Lock the order while creating the provider checkout. Client edit
            # and cancellation paths take the same lock and recheck their
            # state, preventing a checkout from being created for a revised or
            # cancelled brief in a concurrent production request.
            with transaction.atomic():
                order = get_object_or_404(Order.objects.select_for_update().select_related("client"), pk=order.pk)
                if order.payment_status != Order.PaymentStatus.PENDING or order.status not in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}:
                    messages.info(request, "This order is not available for payment.")
                    return redirect("orders:detail", order_number=order.order_number)
                existing_processing_payment = (
                    Payment.objects.filter(order=order, status=Payment.Status.PROCESSING)
                    .order_by("-created_at")
                    .first()
                )
                if existing_processing_payment:
                    if existing_processing_payment.provider not in {
                        Payment.Provider.STRIPE,
                        Payment.Provider.PAYSTACK,
                    }:
                        messages.error(
                            request,
                            "A legacy checkout is still processing and cannot be resumed. Contact an administrator for assistance.",
                        )
                        return redirect("payments:detail", payment_id=existing_processing_payment.pk)
                    same_choice = (
                        existing_processing_payment.provider == form.cleaned_data["provider"]
                        and existing_processing_payment.currency == form.cleaned_data["currency"]
                    )
                    if same_choice and existing_processing_payment.checkout_url and not _checkout_is_stale(existing_processing_payment):
                        return HttpResponseRedirect(existing_processing_payment.checkout_url)
                    # A different method or currency, or an old session: close
                    # the previous checkout with the provider first. If it was
                    # actually paid, settle it instead of charging again.
                    outcome = _release_for_learner(request, existing_processing_payment)
                    if outcome == CHECKOUT_PAID:
                        return redirect("payments:detail", payment_id=existing_processing_payment.pk)
                    if outcome != CHECKOUT_CANCELLED:
                        return redirect("payments:detail", payment_id=existing_processing_payment.pk)
                order.reprice_for_currency(form.cleaned_data["currency"])
                payment = create_payment(
                    order,
                    form.cleaned_data["provider"],
                    form.cleaned_data["currency"],
                )
                if payment.status == Payment.Status.PROCESSING:
                    # A prior click already created the provider session. Never
                    # overwrite its reference or create a second charge path.
                    if payment.checkout_url:
                        return HttpResponseRedirect(payment.checkout_url)
                    messages.info(request, "A payment checkout is already being prepared. Open the payment record for its current status.")
                    return redirect("payments:detail", payment_id=payment.pk)
                if payment.provider == Payment.Provider.PAYSTACK:
                    success_url = request.build_absolute_uri(
                        reverse("payments:paystack_callback", kwargs={"payment_id": payment.pk})
                    )
                else:
                    # Stripe replaces {CHECKOUT_SESSION_ID}; the return page
                    # confirms the session with Stripe in case the webhook is late.
                    success_url = (
                        request.build_absolute_uri(reverse("payments:detail", kwargs={"payment_id": payment.pk}))
                        + "?provider=success&session_id={CHECKOUT_SESSION_ID}"
                    )
                cancel_url = request.build_absolute_uri(reverse("payments:checkout", kwargs={"order_number": order.order_number})) + "?provider=cancelled"
                checkout_url = create_provider_checkout(payment, success_url, cancel_url)
        except PaymentProviderError as exc:
            messages.error(request, str(exc))
        else:
            log_event(
                request,
                "payment.checkout_started",
                payment,
                {
                    "provider": payment.provider,
                    "currency": payment.currency,
                    "amount": str(payment.amount),
                    "order_number": order.order_number,
                },
            )
            return HttpResponseRedirect(checkout_url)
    return render(
        request,
        "payments/checkout.html",
        {
            "form": form,
            "order": order,
            "currency_rates": PricingConfiguration.current().currency_rates(order.page_count),
            "available_providers": available_providers,
            "open_checkout": open_checkout,
        },
    )


STRIPE_SESSION_LIFETIME = timedelta(hours=23)


def _checkout_is_stale(payment):
    """Stripe sessions expire after 24 hours; never send a learner to a dead link."""

    return payment.provider == Payment.Provider.STRIPE and payment.updated_at < timezone.now() - STRIPE_SESSION_LIFETIME


def _release_for_learner(request, payment, *, reason="The learner left or replaced the checkout."):
    try:
        outcome = release_checkout(payment, reason=reason)
    except PaymentProviderUnavailable:
        messages.info(
            request,
            "We could not reach the payment provider to close your previous checkout. Please try again in a few minutes.",
        )
        return None
    except PaymentProviderError as exc:
        messages.error(request, str(exc))
        return None
    if outcome == CHECKOUT_PAID:
        messages.success(request, "Good news: your previous checkout was paid. No further payment is needed.")
    elif outcome == CHECKOUT_CANCELLED:
        log_event(request, "payment.checkout_cancelled", payment, {"order_number": payment.order.order_number})
    else:
        messages.info(request, "Your previous payment is still being confirmed by the provider. Please check back shortly.")
    return outcome


@role_required(UserRole.ADMIN, UserRole.CLIENT)
@require_POST
def cancel_checkout(request, payment_id):
    """Close an unpaid checkout so the learner can start again or switch method."""

    payment = _get_accessible_payment(request, payment_id)
    if not payment.is_open:
        messages.info(request, "This checkout is already closed.")
        return redirect("payments:detail", payment_id=payment.pk)
    actor = "an administrator" if request.user.is_administrator else "the learner"
    outcome = _release_for_learner(request, payment, reason=f"Checkout cancelled by {actor}.")
    if outcome == CHECKOUT_CANCELLED:
        messages.success(request, "Checkout cancelled. No payment was taken.")
        if not request.user.is_administrator:
            return redirect("payments:checkout", order_number=payment.order.order_number)
    return redirect("payments:detail", payment_id=payment.pk)


@role_required(UserRole.ADMIN, UserRole.CLIENT)
def payment_detail(request, payment_id):
    payment = _get_accessible_payment(request, payment_id)
    session_id = request.GET.get("session_id", "")
    if (
        request.GET.get("provider") == "success"
        and payment.provider == Payment.Provider.STRIPE
        and payment.is_open
        and session_id
        and session_id == payment.checkout_reference
    ):
        # Stripe's recommended second fulfilment path: confirm on the return
        # page as well as by webhook, using the same idempotent function.
        try:
            payment, _ = fulfill_stripe_session(retrieve_stripe_session(session_id))
        except (PaymentProviderError, Payment.DoesNotExist):
            messages.info(request, "Your payment is being confirmed. This page will show it as paid shortly.")
        else:
            messages.success(request, "Thank you. Your payment is confirmed.")
        return redirect("payments:detail", payment_id=payment.pk)
    return render(
        request,
        "payments/payment_detail.html",
        {"payment": payment, "can_cancel_checkout": payment.status == Payment.Status.PROCESSING},
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def refund(request, payment_id):
    payment = _get_accessible_payment(request, payment_id)
    if not payment.can_record_refund:
        messages.error(request, "This payment has no refundable settled balance.")
        return redirect("payments:detail", payment_id=payment.pk)
    form = RefundPaymentForm(request.POST or None, payment=payment)
    if request.method == "POST" and form.is_valid():
        try:
            refund_record = payment.record_refund(
                amount=form.cleaned_data["amount"],
                provider_reference=form.cleaned_data["provider_reference"],
                reason=form.cleaned_data["reason"],
                recorded_by=request.user,
            )
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            log_event(
                request,
                "payment.refund_recorded",
                refund_record,
                {
                    "payment_id": payment.pk,
                    "amount": str(refund_record.amount),
                },
            )
            messages.success(request, "Verified refund recorded.")
            return redirect("payments:detail", payment_id=payment.pk)
    return render(request, "payments/refund_form.html", {"form": form, "payment": payment})


@role_required(UserRole.WRITER)
def writer_payout_history(request):
    """Show a writer only the payout records assigned to their account."""

    # role_required deliberately lets administrators through elsewhere. This
    # financial history is writer-scoped, so administrators use the separate
    # management view instead.
    if request.user.role != UserRole.WRITER:
        raise PermissionDenied("Writer payout history is available only to writers.")
    mark_area_alerts_read(request, "payouts")
    payouts = (
        WriterPayout.objects.for_writer(request.user)
        .select_related("order", "order__client", "recorded_by")
    )
    metrics = {
        "paid": payouts.filter(status=WriterPayout.Status.PAID).total_amount(),
        "pending": payouts.filter(status=WriterPayout.Status.PENDING).total_amount(),
        "on_hold": payouts.filter(status=WriterPayout.Status.ON_HOLD).total_amount(),
    }
    return render(request, "payments/writer_payout_list.html", {"payouts": payouts, "metrics": metrics})


@role_required(UserRole.ADMIN)
def writer_payout_admin_list(request):
    payouts = WriterPayout.objects.select_related("order", "writer", "recorded_by")
    filter_form = WriterPayoutListFilterForm(request.GET)
    if filter_form.is_valid():
        cleaned = filter_form.cleaned_data
        if cleaned["order_number"]:
            payouts = payouts.filter(order__order_number__iexact=cleaned["order_number"].strip())
        if cleaned["writer_email"]:
            payouts = payouts.filter(writer__email__iexact=cleaned["writer_email"])
        if cleaned["status"]:
            payouts = payouts.filter(status=cleaned["status"])
    metrics = {
        "paid": payouts.filter(status=WriterPayout.Status.PAID).total_amount(),
        "pending": payouts.filter(status=WriterPayout.Status.PENDING).total_amount(),
        "on_hold": payouts.filter(status=WriterPayout.Status.ON_HOLD).total_amount(),
    }
    return render(
        request,
        "payments/writer_payout_admin_list.html",
        {"payouts": payouts, "filter_form": filter_form, "metrics": metrics},
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def writer_payout_manage(request, payout_id):
    payout = get_object_or_404(WriterPayout.objects.select_related("order", "writer", "recorded_by"), pk=payout_id)
    form = WriterPayoutStatusForm(request.POST or None, payout=payout)
    if request.method == "POST" and form.is_valid():
        try:
            payout.transition_to(
                status=form.cleaned_data["status"],
                actor=request.user,
                hold_reason=form.cleaned_data["hold_reason"],
                payout_reference=form.cleaned_data["payout_reference"],
            )
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            log_event(
                request,
                "writer_payout.reconciled",
                payout,
                {"order_number": payout.order.order_number, "status": payout.status, "amount": str(payout.amount)},
            )
            from communications.services import notify_payout_updated

            notify_payout_updated(payout)
            messages.success(request, "Writer payout ledger updated.")
            return redirect("payments:writer_payout_admin_list")
    return render(request, "payments/writer_payout_manage.html", {"payout": payout, "form": form})


@role_required(UserRole.ADMIN)
def report(request):
    filter_form = PaymentReportFilterForm(request.GET)
    payments = _payment_queryset_for(request).filter(status__in=SETTLED_PAYMENT_STATUSES, paid_at__isnull=False)
    if filter_form.is_valid():
        cleaned = filter_form.cleaned_data
        if cleaned["provider"]:
            payments = payments.filter(provider=cleaned["provider"])
        if cleaned["currency"]:
            payments = payments.filter(currency=cleaned["currency"])
        if cleaned["status"]:
            payments = payments.filter(status=cleaned["status"])
        payments = _filter_by_date_range(payments, "paid_at", cleaned)
    payments = payments.order_by("-paid_at", "-pk")
    refunds = PaymentRefund.objects.filter(payment__in=payments)
    currency_totals = _financial_currency_totals(payments, refunds)
    gbp_totals = next((entry for entry in currency_totals if entry["currency"] == Payment.Currency.GBP), None)
    metrics = {
        "settled_count": payments.count(),
        # These aliases preserve the old all-GBP context contract for any
        # custom deployments. New templates use currency_totals instead.
        "gross_revenue": gbp_totals["gross"] if gbp_totals else Decimal("0.00"),
        "refund_total": gbp_totals["refunded"] if gbp_totals else Decimal("0.00"),
        "net_revenue": gbp_totals["net"] if gbp_totals else Decimal("0.00"),
        "currency_totals": currency_totals,
    }
    if request.GET.get("export") == "csv" and filter_form.is_valid():
        response = HttpResponse(content_type="text/csv")
        filename_date = timezone.localdate().isoformat()
        response["Content-Disposition"] = f'attachment; filename="payment-report-{filename_date}.csv"'
        writer = csv.writer(response)
        writer.writerow(["CIPD Help Forum payment report"])
        writer.writerow(["Settlement period", filter_form.cleaned_data.get("date_from") or "All time", filter_form.cleaned_data.get("date_to") or "All time"])
        writer.writerow([])
        writer.writerow(
            [
                "Paid at",
                "Receipt",
                "Invoice",
                "Order",
                "Client",
                "Provider",
                "Currency",
                "Status",
                "Gross",
                "Refunded",
                "Net",
            ]
        )
        for payment in payments:
            refunded_amount = payment.refunded_amount
            writer.writerow(
                [
                    payment.paid_at.isoformat() if payment.paid_at else "",
                    _csv_cell(payment.receipt_number),
                    _csv_cell(payment.invoice_number),
                    _csv_cell(payment.order.order_number),
                    _csv_cell(payment.client.email),
                    payment.provider_label,
                    payment.currency,
                    payment.get_status_display(),
                    f"{payment.amount:.2f}",
                    f"{refunded_amount:.2f}",
                    f"{payment.amount - refunded_amount:.2f}",
                ]
            )
        writer.writerow([])
        writer.writerow(["Totals by currency"])
        writer.writerow(["Currency", "Gross", "Refunded", "Net"])
        for total in currency_totals:
            writer.writerow(
                [
                    total["currency"],
                    f"{total['gross']:.2f}",
                    f"{total['refunded']:.2f}",
                    f"{total['net']:.2f}",
                ]
            )
        return response
    return render(
        request,
        "payments/payment_report.html",
        {
            "filter_form": filter_form,
            "payments": payments,
            "metrics": metrics,
        },
    )


@role_required(UserRole.ADMIN, UserRole.CLIENT)
@require_GET
def receipt(request, payment_id):
    payment = _get_accessible_payment(request, payment_id)
    if not payment.receipt_number or payment.status not in SETTLED_PAYMENT_STATUSES:
        return HttpResponseBadRequest("A receipt is available after payment confirmation.")
    response = render(request, "payments/receipt.html", {"payment": payment})
    response["Content-Disposition"] = f'inline; filename="{payment.receipt_number}.html"'
    return response


@role_required(UserRole.ADMIN, UserRole.CLIENT)
@require_GET
def invoice(request, payment_id):
    payment = _get_accessible_payment(request, payment_id)
    if not payment.invoice_number:
        return HttpResponseBadRequest("An invoice is not available for this payment.")
    response = render(request, "payments/invoice.html", {"payment": payment})
    response["Content-Disposition"] = f'inline; filename="{payment.invoice_number}.html"'
    return response


@role_required(UserRole.CLIENT)
@require_GET
def paystack_callback(request, payment_id):
    """Verify the returned Paystack reference before showing a settled order."""

    payment = get_object_or_404(
        Payment.objects.select_related("order", "client"),
        pk=payment_id,
        client=request.user,
        provider=Payment.Provider.PAYSTACK,
    )
    reference = request.GET.get("reference") or request.GET.get("trxref", "")
    try:
        _settle_verified_paystack_payment(payment, reference)
    except PaymentProviderUnavailable:
        messages.info(request, "Paystack is still confirming this payment. Refresh the payment record shortly.")
    except PaymentVerificationError:
        messages.error(request, "Paystack could not verify this payment. Contact support if the charge was completed.")
    except PaymentProviderError:
        messages.error(request, "Paystack payment confirmation is currently unavailable. Refresh the payment record shortly.")
    else:
        messages.success(request, "Your Paystack payment has been verified.")
    return redirect("payments:detail", payment_id=payment.pk)


STRIPE_FULFILMENT_EVENTS = {"checkout.session.completed", "checkout.session.async_payment_succeeded"}
STRIPE_CLOSING_EVENTS = {"checkout.session.expired", "checkout.session.async_payment_failed"}


@csrf_exempt
@require_http_methods(["POST"])
def stripe_webhook(request):
    """Verify Stripe's signature, then verify the authoritative session total."""
    if not settings.STRIPE_WEBHOOK_SECRET:
        logger.error("Stripe webhook received but STRIPE_WEBHOOK_SECRET is not configured.")
        return HttpResponse(status=503)
    try:
        import stripe

        event = stripe.Webhook.construct_event(
            request.body,
            request.headers.get("Stripe-Signature", ""),
            settings.STRIPE_WEBHOOK_SECRET,
        )
    except Exception:
        return HttpResponseBadRequest("Invalid webhook signature.")

    event_type = event["type"]
    if event_type not in STRIPE_FULFILMENT_EVENTS | STRIPE_CLOSING_EVENTS:
        return HttpResponse(status=200)
    session = event["data"]["object"]
    if event_type in STRIPE_CLOSING_EVENTS:
        try:
            payment = Payment.objects.get(
                pk=int((session.get("metadata") or {}).get("payment_id")),
                provider=Payment.Provider.STRIPE,
                checkout_reference=session.get("id"),
            )
        except (TypeError, ValueError, Payment.DoesNotExist):
            return HttpResponse(status=200)
        if event_type == "checkout.session.expired":
            payment.mark_cancelled("Stripe checkout session expired before payment.")
        else:
            payment.mark_failed("Stripe reported that the delayed payment failed.")
        return HttpResponse(status=200)
    try:
        fulfill_stripe_session(session)
    except Payment.DoesNotExist:
        # Not one of this site's sessions (for example another integration on
        # the same Stripe account). Acknowledge so Stripe stops retrying.
        logger.warning("Ignored Stripe session %s with no matching payment.", session.get("id"))
        return HttpResponse(status=200)
    except PaymentVerificationError:
        logger.error("Stripe session %s failed amount, currency or status verification.", session.get("id"))
        return HttpResponseBadRequest("Payment verification failed.")
    return HttpResponse(status=200)


@csrf_exempt
@require_http_methods(["POST"])
def paystack_webhook(request):
    """Validate Paystack's HMAC before verifying the transaction with Paystack."""

    if not settings.PAYSTACK_SECRET_KEY:
        return HttpResponse(status=503)
    supplied_signature = request.headers.get("x-paystack-signature", "")
    expected_signature = hmac.new(
        settings.PAYSTACK_SECRET_KEY.encode("utf-8"),
        request.body,
        hashlib.sha512,
    ).hexdigest()
    if not supplied_signature or not hmac.compare_digest(expected_signature, supplied_signature):
        return HttpResponseBadRequest("Invalid webhook signature.")
    try:
        event = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponseBadRequest("Invalid webhook payload.")
    if event.get("event") != "charge.success":
        return HttpResponse(status=200)
    data = event.get("data")
    reference = data.get("reference") if isinstance(data, dict) else ""
    if not isinstance(reference, str) or not reference:
        return HttpResponseBadRequest("Unknown payment.")
    try:
        payment = Payment.objects.select_related("order", "client").get(
            provider=Payment.Provider.PAYSTACK,
            checkout_reference=reference,
        )
    except Payment.DoesNotExist:
        # Not created by this site; acknowledge so Paystack stops retrying.
        logger.warning("Ignored Paystack reference %s with no matching payment.", reference)
        return HttpResponse(status=200)
    try:
        _settle_verified_paystack_payment(payment, reference)
    except PaymentProviderUnavailable:
        # Return a retryable status while Paystack's verification endpoint is
        # unavailable; a signed event must not be treated as settlement alone.
        return HttpResponse(status=503)
    except PaymentVerificationError:
        return HttpResponseBadRequest("Payment verification failed.")
    except PaymentProviderError:
        return HttpResponse(status=503)
    return HttpResponse(status=200)


def _invoice_business_profile():
    return InvoiceBusinessProfile.objects.get_or_create(
        pk=1,
        defaults={"business_name": "The Skills and Business Hub"},
    )[0]


def _snapshot_invoice_logo(invoice, profile, uploaded_logo=None):
    """Copy the current or per-invoice logo into an immutable invoice snapshot."""

    if uploaded_logo is not None:
        content = uploaded_logo.read()
        filename = uploaded_logo.name
    elif profile.logo:
        with profile.logo.open("rb") as logo_file:
            content = logo_file.read()
        filename = profile.logo.name
    else:
        source = settings.BASE_DIR / "static" / "images" / "brand" / "skills-business-hub-logo.jpg"
        content = source.read_bytes()
        filename = source.name

    suffix = Path(filename).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        suffix = ".jpg"
    invoice.business_logo.save(
        f"{invoice.invoice_number}-logo{suffix}",
        ContentFile(content),
        save=True,
    )


def _snapshot_invoice_signature(invoice, profile, uploaded_signature=None):
    """Save an uploaded or default business signature with this invoice."""

    if uploaded_signature is not None:
        content = uploaded_signature.read()
        filename = uploaded_signature.name
    elif profile.signature:
        with profile.signature.open("rb") as signature_file:
            content = signature_file.read()
        filename = profile.signature.name
    else:
        return

    suffix = Path(filename).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png"}:
        suffix = ".png"
    invoice.business_signature.save(
        f"{invoice.invoice_number}-signature{suffix}",
        ContentFile(content),
        save=True,
    )


def _invoice_form_context(form, item_formset, *, title, profile, invoice=None):
    return {
        "form": form,
        "item_formset": item_formset,
        "page_title": title,
        "business_profile": profile,
        "invoice": invoice,
    }


@role_required(UserRole.ADMIN)
@require_GET
def invoice_list(request):
    invoices = Invoice.objects.all().prefetch_related("items")
    selected_status = request.GET.get("status", "")
    if selected_status in Invoice.Status.values:
        invoices = invoices.filter(status=selected_status)
    search = (request.GET.get("q") or "").strip()
    if search:
        invoices = invoices.filter(
            models.Q(invoice_number__icontains=search)
            | models.Q(customer_name__icontains=search)
            | models.Q(customer_email__icontains=search)
        )
    return render(
        request,
        "payments/invoice_list.html",
        {
            "invoices": invoices,
            "selected_status": selected_status,
            "invoice_statuses": Invoice.Status.choices,
            "search": search,
        },
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def invoice_business_profile(request):
    profile = _invoice_business_profile()
    form = InvoiceBusinessProfileForm(request.POST or None, request.FILES or None, instance=profile)
    if request.method == "POST" and form.is_valid():
        profile = form.save()
        log_event(request, "invoice.business_profile_updated", profile)
        messages.success(request, "Invoice business details have been updated.")
        return redirect("payments:invoice_business_profile")
    return render(
        request,
        "payments/invoice_business_profile.html",
        {"form": form, "business_profile": profile},
    )


def _line_subtotal(formset):
    return sum(
        (
            item_form.cleaned_data["quantity"] * item_form.cleaned_data["unit_price"]
            for item_form in formset.forms
            if item_form.cleaned_data
            and not item_form.cleaned_data.get("DELETE")
            and item_form.cleaned_data.get("description")
            and item_form.cleaned_data.get("quantity") is not None
            and item_form.cleaned_data.get("unit_price") is not None
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def invoice_create(request):
    profile = _invoice_business_profile()
    today = timezone.localdate()
    form = InvoiceForm(
        request.POST or None,
        request.FILES or None,
        business_profile=profile,
        initial={"issue_date": today, "due_date": today + timedelta(days=14)},
    )
    item_formset = InvoiceLineItemFormSet(request.POST or None, prefix="items")

    if request.method == "POST" and form.is_valid() and item_formset.is_valid():
        subtotal = _line_subtotal(item_formset)
        if form.cleaned_data["discount_amount"] > subtotal:
            form.add_error("discount_amount", "Discount cannot exceed the invoice subtotal.")
        else:
            invoice = form.save(commit=False)
            invoice.created_by = request.user
            invoice.save()
            _snapshot_invoice_logo(invoice, profile, form.cleaned_data.get("logo_override"))
            _snapshot_invoice_signature(invoice, profile, form.cleaned_data.get("signature_override"))
            item_formset.instance = invoice
            item_formset.save()
            log_event(request, "invoice.created", invoice, {"currency": invoice.currency, "amount": str(invoice.total_amount)})
            messages.success(request, f"Invoice {invoice.invoice_number} has been created.")
            return redirect("payments:invoice_detail", invoice_id=invoice.pk)

    return render(
        request,
        "payments/invoice_form.html",
        _invoice_form_context(form, item_formset, title="Create Invoice", profile=profile),
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def invoice_edit(request, invoice_id):
    invoice = get_object_or_404(Invoice, pk=invoice_id)
    profile = _invoice_business_profile()
    form = InvoiceForm(
        request.POST or None,
        request.FILES or None,
        instance=invoice,
        business_profile=profile,
    )
    item_formset = InvoiceLineItemFormSet(request.POST or None, instance=invoice, prefix="items")

    if request.method == "POST" and form.is_valid() and item_formset.is_valid():
        subtotal = _line_subtotal(item_formset)
        if form.cleaned_data["discount_amount"] > subtotal:
            form.add_error("discount_amount", "Discount cannot exceed the invoice subtotal.")
        else:
            invoice = form.save()
            if form.cleaned_data.get("logo_override"):
                _snapshot_invoice_logo(invoice, profile, form.cleaned_data["logo_override"])
            if form.cleaned_data.get("signature_override"):
                _snapshot_invoice_signature(invoice, profile, form.cleaned_data["signature_override"])
            item_formset.instance = invoice
            item_formset.save()
            log_event(request, "invoice.updated", invoice, {"currency": invoice.currency, "amount": str(invoice.total_amount)})
            messages.success(request, f"Invoice {invoice.invoice_number} has been updated.")
            return redirect("payments:invoice_detail", invoice_id=invoice.pk)

    return render(
        request,
        "payments/invoice_form.html",
        _invoice_form_context(form, item_formset, title=f"Edit {invoice.invoice_number}", profile=profile, invoice=invoice),
    )


@role_required(UserRole.ADMIN)
@require_GET
def invoice_detail(request, invoice_id):
    invoice = get_object_or_404(Invoice.objects.prefetch_related("items"), pk=invoice_id)
    return render(request, "payments/invoice_detail.html", {"invoice": invoice})


@role_required(UserRole.ADMIN)
@require_GET
def invoice_pdf(request, invoice_id):
    invoice = get_object_or_404(Invoice.objects.prefetch_related("items"), pk=invoice_id)
    pdf = render_invoice_pdf(invoice)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{invoice.invoice_number}.pdf"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


@role_required(UserRole.ADMIN)
@require_POST
def invoice_email(request, invoice_id):
    invoice = get_object_or_404(Invoice.objects.prefetch_related("items"), pk=invoice_id)
    if invoice.status in {Invoice.Status.PAID, Invoice.Status.VOID}:
        messages.error(request, "Paid or void invoices cannot be emailed for payment.")
        return redirect("payments:invoice_detail", invoice_id=invoice.pk)
    if settings.EMAIL_BACKEND.endswith(".console.EmailBackend"):
        messages.error(
            request,
            "Email delivery is not configured. Set a real email backend and sender credentials before sending this invoice.",
        )
        return redirect("payments:invoice_detail", invoice_id=invoice.pk)

    try:
        pdf = render_invoice_pdf(invoice)
        email = EmailMessage(
            subject=f"Invoice {invoice.invoice_number} from {invoice.business_name}",
            body=(
                f"Hello {invoice.customer_name},\n\n"
                f"Please find attached invoice {invoice.invoice_number} for {invoice.display_total}. "
                f"Payment is due by {invoice.due_date:%d %b %Y} ({invoice.payment_terms}).\n\n"
                f"Regards,\n{invoice.business_name}"
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[invoice.customer_email],
            reply_to=[invoice.business_email],
        )
        email.attach(f"{invoice.invoice_number}.pdf", pdf, "application/pdf")
        sent = email.send(fail_silently=False)
    except Exception:
        messages.error(request, "The invoice could not be emailed. Check the email configuration and try again.")
        return redirect("payments:invoice_detail", invoice_id=invoice.pk)

    if not sent:
        messages.error(request, "The email service did not accept the invoice message.")
        return redirect("payments:invoice_detail", invoice_id=invoice.pk)

    invoice.status = Invoice.Status.SENT
    invoice.sent_at = timezone.now()
    invoice.send_count += 1
    invoice.save(update_fields=["status", "sent_at", "send_count", "updated_at"])
    log_event(
        request,
        "invoice.emailed",
        invoice,
        {"recipient": invoice.customer_email, "send_count": invoice.send_count},
    )
    messages.success(request, f"Invoice {invoice.invoice_number} was emailed to {invoice.customer_email}.")
    return redirect("payments:invoice_detail", invoice_id=invoice.pk)


# --- Payments made outside the website -------------------------------------
#
# A learner who pays by bank transfer, mobile money or another method sends a
# payment notice. Nothing is marked paid until an administrator finds the money
# in the business account and confirms the notice, which records a manual
# Payment and moves the order into Available Orders exactly like an online
# payment. Research basis: WooCommerce keeps bank-transfer orders on hold until
# the merchant sees the funds; Stripe and Shopify let a merchant mark an order
# "paid outside" only after reconciling it; payment-fraud guidance warns that a
# screenshot alone is never proof.

PAYABLE_ORDER_STATUSES = {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}
CHECKOUTS_CLEAR = "clear"
CHECKOUTS_BLOCKED = "blocked"


def order_awaits_payment(order):
    return order.payment_status == Order.PaymentStatus.PENDING and order.status in PAYABLE_ORDER_STATUSES


def open_payment_notice(order):
    return order.payment_claims.filter(status=ExternalPaymentClaim.Status.SUBMITTED).first()


def release_open_checkouts(order, *, reason):
    """Close every unfinished online checkout before money is recorded another way.

    Returns ``(CHECKOUTS_CLEAR, None)`` when nothing is open any more,
    ``(CHECKOUT_PAID, payment)`` when a checkout turns out to have been paid,
    or ``(CHECKOUTS_BLOCKED, message)`` when the provider cannot settle it yet.
    """

    for payment in Payment.objects.filter(order=order, status__in=Payment.OPEN_STATUSES):
        try:
            outcome = release_checkout(payment, reason=reason)
        except PaymentProviderUnavailable:
            return CHECKOUTS_BLOCKED, "We could not reach the payment provider to close the online checkout. Try again in a few minutes."
        except PaymentProviderError as exc:
            return CHECKOUTS_BLOCKED, str(exc)
        if outcome == CHECKOUT_PAID:
            return CHECKOUT_PAID, payment
        if outcome != CHECKOUT_CANCELLED:
            return CHECKOUTS_BLOCKED, "The online checkout is still being confirmed by the payment provider. Try again shortly."
    return CHECKOUTS_CLEAR, None


def _get_accessible_claim(request, claim_id):
    claim = get_object_or_404(
        ExternalPaymentClaim.objects.select_related("order", "client", "reviewed_by", "payment"), pk=claim_id
    )
    if not request.user.is_administrator and claim.client_id != request.user.pk:
        raise PermissionDenied("This payment notice is not available to your account.")
    return claim


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def payment_notice_create(request, order_number):
    """A learner reports a payment they made outside the website."""

    order = get_object_or_404(Order.objects.select_related("client"), order_number=order_number)
    if order.client_id != request.user.pk:
        raise PermissionDenied("You cannot report a payment for this order.")
    if not order_awaits_payment(order):
        messages.info(request, "This order does not need a payment.")
        return redirect("orders:detail", order_number=order.order_number)
    existing = open_payment_notice(order)
    if existing:
        messages.info(request, "We are already checking a payment you reported for this order.")
        return redirect("payments:payment_notice_detail", claim_id=existing.pk)

    form = PaymentNoticeForm(request.POST or None, request.FILES or None, order=order)
    if request.method == "POST" and form.is_valid():
        outcome, detail = release_open_checkouts(order, reason="The learner reported paying outside the website.")
        if outcome == CHECKOUT_PAID:
            messages.success(request, "Your online payment for this order has gone through, so no other payment is needed.")
            return redirect("payments:detail", payment_id=detail.pk)
        if outcome == CHECKOUTS_BLOCKED:
            form.add_error(
                None,
                f"{detail} Your details are kept below; attach the receipt again before sending.",
            )
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                locked = Order.objects.select_for_update().get(pk=order.pk)
                if not order_awaits_payment(locked):
                    messages.info(request, "This order does not need a payment.")
                    return redirect("orders:detail", order_number=order.order_number)
                claim = form.save(commit=False)
                claim.order = locked
                claim.client = request.user
                claim.save()
                log_event(
                    request,
                    "payment.notice_submitted",
                    locked,
                    {"payment_notice_id": claim.pk, "amount": str(claim.amount), "currency": claim.currency, "method": claim.method},
                )
                claim_id = claim.pk
                transaction.on_commit(lambda: _notify_payment_notice_submitted(claim_id))
        except IntegrityError:
            existing = open_payment_notice(order)
            messages.info(request, "We are already checking a payment you reported for this order.")
            if existing:
                return redirect("payments:payment_notice_detail", claim_id=existing.pk)
            return redirect("orders:detail", order_number=order.order_number)
        messages.success(
            request,
            "Thank you. We will check the payment and confirm your order, usually within one working day.",
        )
        return redirect("payments:payment_notice_detail", claim_id=claim.pk)

    rates = PricingConfiguration.current()
    amounts_due = [
        {"currency": currency, "display": format_currency(amount_due_in_currency(order, currency), currency)}
        for currency in Payment.Currency.values
    ]
    return render(
        request,
        "payments/payment_notice_form.html",
        {
            "order": order,
            "form": form,
            "amounts_due": amounts_due,
            "words_per_page": rates.words_per_page,
            "previous_notices": order.payment_claims.exclude(status=ExternalPaymentClaim.Status.SUBMITTED),
        },
    )


def _notify_payment_notice_submitted(claim_id):
    try:
        from communications.services import notify_payment_notice_submitted

        notify_payment_notice_submitted(ExternalPaymentClaim.objects.select_related("order", "client").get(pk=claim_id))
    except Exception:
        logger.exception("Could not notify administrators about payment notice %s", claim_id)


@role_required(UserRole.ADMIN, UserRole.CLIENT)
def payment_notice_detail(request, claim_id):
    claim = _get_accessible_claim(request, claim_id)
    order = claim.order
    context = {"claim": claim, "order": order, "order_awaits_payment": order_awaits_payment(order)}
    if request.user.is_administrator:
        duplicates = claim.duplicate_references()
        context.update(
            {
                "confirm_form": PaymentNoticeConfirmForm(claim=claim),
                "reject_form": PaymentNoticeRejectForm(),
                "duplicate_payments": duplicates["payments"],
                "duplicate_notices": duplicates["notices"],
                "settled_payment": order.payments.filter(status__in=SETTLED_PAYMENT_STATUSES).first(),
                "open_checkout": order.payments.filter(status__in=Payment.OPEN_STATUSES).first(),
            }
        )
    return render(request, "payments/payment_notice_detail.html", context)


@role_required(UserRole.ADMIN)
@require_POST
def payment_notice_confirm(request, claim_id):
    claim = _get_accessible_claim(request, claim_id)
    form = PaymentNoticeConfirmForm(request.POST, claim=claim)
    if not claim.is_open:
        messages.info(request, "This payment notice has already been reviewed.")
        return redirect("payments:payment_notice_detail", claim_id=claim.pk)
    if not form.is_valid():
        duplicates = claim.duplicate_references()
        return render(
            request,
            "payments/payment_notice_detail.html",
            {
                "claim": claim,
                "order": claim.order,
                "order_awaits_payment": order_awaits_payment(claim.order),
                "confirm_form": form,
                "reject_form": PaymentNoticeRejectForm(),
                "duplicate_payments": duplicates["payments"],
                "duplicate_notices": duplicates["notices"],
                "settled_payment": claim.order.payments.filter(status__in=SETTLED_PAYMENT_STATUSES).first(),
                "open_checkout": claim.order.payments.filter(status__in=Payment.OPEN_STATUSES).first(),
            },
            status=400,
        )
    outcome, detail = release_open_checkouts(claim.order, reason="An administrator confirmed a payment made outside the website.")
    if outcome == CHECKOUT_PAID:
        messages.warning(
            request,
            "The learner's online checkout was paid, so the order is already paid. If they also paid outside the website, refund that payment and decline this notice.",
        )
        return redirect("payments:payment_notice_detail", claim_id=claim.pk)
    if outcome == CHECKOUTS_BLOCKED:
        messages.error(request, detail)
        return redirect("payments:payment_notice_detail", claim_id=claim.pk)
    data = form.cleaned_data
    details = {
        "payment_method": claim.get_method_display(),
        "amount_received": str(data["amount_received"]),
        "amount_due": str(data.get("amount_due", "")),
        "paid_on": claim.paid_on.isoformat(),
        "payer_name": claim.payer_name,
        "learner_reference": claim.transaction_reference,
        "paid_to": claim.paid_to,
        "difference_accepted": bool(data.get("accept_difference")) and data["amount_received"] != data.get("amount_due"),
    }
    try:
        with transaction.atomic():
            payment = Payment.confirm_external_payment(
                order_id=claim.order_id,
                actor=request.user,
                provider_reference=data["reference"],
                confirmation_note=data["note"],
                currency=data["currency"],
                claim_id=claim.pk,
                details=details,
            )
            log_event(
                request,
                "payment.notice_confirmed",
                payment.order,
                {"payment_id": payment.pk, "payment_notice_id": claim.pk, "amount": str(payment.amount), "currency": payment.currency},
            )
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("payments:payment_notice_detail", claim_id=claim.pk)
    send_payment_confirmation_once(payment)
    messages.success(request, "Payment confirmed. The order is paid and now in Available Orders.")
    return redirect("payments:detail", payment_id=payment.pk)


@role_required(UserRole.ADMIN)
@require_POST
def payment_notice_reject(request, claim_id):
    claim = _get_accessible_claim(request, claim_id)
    form = PaymentNoticeRejectForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Tell the learner why the payment could not be confirmed.")
        return redirect("payments:payment_notice_detail", claim_id=claim.pk)
    try:
        claim.reject(actor=request.user, reason=form.cleaned_data["reason"])
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("payments:payment_notice_detail", claim_id=claim.pk)
    log_event(request, "payment.notice_declined", claim.order, {"payment_notice_id": claim.pk})
    messages.success(request, "Notice declined. The learner has been told why and the order stays unpaid.")
    return redirect("payments:payment_notice_list")


@role_required(UserRole.CLIENT)
@require_POST
def payment_notice_withdraw(request, claim_id):
    claim = _get_accessible_claim(request, claim_id)
    try:
        claim.withdraw(actor=request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("payments:payment_notice_detail", claim_id=claim.pk)
    log_event(request, "payment.notice_withdrawn", claim.order, {"payment_notice_id": claim.pk})
    messages.success(request, "Payment notice withdrawn. You can pay online or send new payment details.")
    return redirect("orders:detail", order_number=claim.order.order_number)


PROOF_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
}


@role_required(UserRole.ADMIN, UserRole.CLIENT)
@require_GET
def payment_notice_proof(request, claim_id):
    """Serve a receipt privately to its learner and to administrators."""

    claim = _get_accessible_claim(request, claim_id)
    if not claim.proof:
        raise Http404("No receipt was uploaded.")
    try:
        handle = claim.proof.open("rb")
    except (FileNotFoundError, OSError) as exc:
        raise Http404("The receipt file is no longer available.") from exc
    suffix = Path(claim.proof.name).suffix.lower()
    response = FileResponse(
        handle,
        as_attachment=request.GET.get("download") == "1" or suffix == ".heic",
        filename=claim.proof_filename or f"receipt{suffix}",
        content_type=PROOF_CONTENT_TYPES.get(suffix, "application/octet-stream"),
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    response["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
    return response


@role_required(UserRole.ADMIN)
def payment_notice_list(request):
    status = request.GET.get("status", ExternalPaymentClaim.Status.SUBMITTED)
    claims = ExternalPaymentClaim.objects.select_related("order", "client", "reviewed_by")
    if status in ExternalPaymentClaim.Status.values:
        claims = claims.filter(status=status)
    else:
        status = "all"
    counts = dict(
        ExternalPaymentClaim.objects.order_by().values_list("status").annotate(total=models.Count("id"))
    )
    return render(
        request,
        "payments/payment_notice_list.html",
        {
            "claims": claims[:200],
            "status": status,
            "status_tabs": [
                {"value": value, "label": label, "count": counts.get(value, 0)}
                for value, label in ExternalPaymentClaim.Status.choices
            ],
        },
    )
