import csv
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
from django.db import models, transaction
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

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
    PaymentReportFilterForm,
    RefundPaymentForm,
    WriterPayoutListFilterForm,
    WriterPayoutStatusForm,
)
from .models import Invoice, InvoiceBusinessProfile, Payment, PaymentRefund, WriterPayout, totals_by_currency
from .invoice_pdf import render_invoice_pdf
from .notifications import send_payment_confirmation_once
from .services import (
    PaymentProviderError,
    PaymentProviderUnavailable,
    PaymentVerificationError,
    confirm_verified_payment,
    create_payment,
    create_provider_checkout,
    verify_paystack_transaction,
)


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
    return render(
        request,
        "payments/payment_list.html",
        {
            "payments": payments,
            "payment_filter_form": payment_filter_form,
            "unpaid_orders": unpaid_orders,
        },
    )


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def checkout(request, order_number):
    order = get_object_or_404(Order.objects.select_related("client"), order_number=order_number)
    if not request.user.is_administrator and order.client_id != request.user.pk:
        raise PermissionDenied("You cannot pay for this order.")
    if order.payment_status != Order.PaymentStatus.PENDING or order.status not in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}:
        messages.info(request, "This order is not available for payment.")
        return redirect("orders:detail", order_number=order.order_number)
    form = CheckoutForm(
        request.POST or None,
        initial={"currency": order.currency},
    )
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
                    if (
                        existing_processing_payment.provider != form.cleaned_data["provider"]
                        or existing_processing_payment.currency != form.cleaned_data["currency"]
                    ):
                        messages.info(
                            request,
                            "A payment checkout is already in progress. Complete or wait for that checkout before choosing another method or currency.",
                        )
                        return redirect("payments:detail", payment_id=existing_processing_payment.pk)
                    if existing_processing_payment.checkout_url:
                        return HttpResponseRedirect(existing_processing_payment.checkout_url)
                    messages.info(request, "A payment checkout is already being prepared. Open the payment record for its current status.")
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
                    success_url = request.build_absolute_uri(reverse("payments:detail", kwargs={"payment_id": payment.pk})) + "?provider=success"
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
        },
    )


@role_required(UserRole.ADMIN, UserRole.CLIENT)
def payment_detail(request, payment_id):
    payment = _get_accessible_payment(request, payment_id)
    return render(request, "payments/payment_detail.html", {"payment": payment})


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


@csrf_exempt
@require_http_methods(["POST"])
def stripe_webhook(request):
    """Verify Stripe's signature, then verify the authoritative session total."""
    if not settings.STRIPE_WEBHOOK_SECRET:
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

    if event["type"] not in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
        return HttpResponse(status=200)
    session = event["data"]["object"]
    metadata = session.get("metadata", {})
    try:
        payment = Payment.objects.select_related("order").get(
            pk=int(metadata["payment_id"]),
            provider=Payment.Provider.STRIPE,
            checkout_reference=session["id"],
        )
        amount_matches = session.get("amount_total") == int(payment.amount * Decimal("100"))
        currency_matches = str(session.get("currency", "")).upper() == payment.currency
    except (KeyError, ValueError, TypeError, Payment.DoesNotExist):
        return HttpResponseBadRequest("Unknown payment.")
    if session.get("payment_status") != "paid" or not amount_matches or not currency_matches:
        return HttpResponseBadRequest("Payment verification failed.")
    provider_reference = session.get("payment_intent") or session["id"]
    was_succeeded = payment.status == Payment.Status.SUCCEEDED
    payment = confirm_verified_payment(payment.pk, provider_reference, {"checkout_session": session["id"]})
    if not was_succeeded:
        send_payment_confirmation_once(payment)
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
        return HttpResponseBadRequest("Unknown payment.")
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
