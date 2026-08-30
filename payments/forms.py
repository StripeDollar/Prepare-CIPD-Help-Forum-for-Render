from decimal import Decimal

from django import forms

from .models import Payment, WriterPayout
from .services import PROVIDER_CURRENCIES as PROVIDER_CURRENCY_SUPPORT


class CheckoutForm(forms.Form):
    """Collect a supported hosted payment provider and currency.

    The browser uses ``provider_currency_options`` to keep the currency menu
    focused, while ``clean`` remains the no-JavaScript and tamper-resistant
    validation layer. Provider adapters perform the same validation before a
    checkout session is created.
    """

    PROVIDER_CURRENCIES = PROVIDER_CURRENCY_SUPPORT
    CURRENCY_CHOICES = [
        ("GBP", "British pound (GBP \u00A3)"),
        ("EUR", "Euro (EUR \u20AC)"),
        ("USD", "US dollar (USD $)"),
    ]

    provider = forms.ChoiceField(
        label="Payment method",
        choices=[
            (Payment.Provider.STRIPE, "Stripe"),
            (Payment.Provider.PAYSTACK, "Paystack"),
        ],
        initial=Payment.Provider.STRIPE,
    )
    currency = forms.ChoiceField(
        label="Payment currency",
        choices=CURRENCY_CHOICES,
        initial="GBP",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["provider"].widget.attrs["data-checkout-provider"] = ""
        self.fields["currency"].widget.attrs["data-checkout-currency"] = ""
        self.fields["currency"].widget.attrs["aria-describedby"] = "checkout-currency-help"
        self.provider_currency_options = {
            provider: list(currencies)
            for provider, currencies in self.PROVIDER_CURRENCIES.items()
        }

    def clean(self):
        cleaned = super().clean()
        provider = cleaned.get("provider")
        currency = cleaned.get("currency")
        supported_currencies = self.PROVIDER_CURRENCIES.get(provider, ())
        if provider and currency and currency not in supported_currencies:
            self.add_error("currency", "Choose a currency supported by the selected payment method.")
        return cleaned


class DateRangeFilterForm(forms.Form):
    date_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))

    def clean(self):
        cleaned = super().clean()
        date_from = cleaned.get("date_from")
        date_to = cleaned.get("date_to")
        if date_from and date_to and date_from > date_to:
            self.add_error("date_to", "End date must be on or after the start date.")
        return cleaned


class PaymentListFilterForm(DateRangeFilterForm):
    order_number = forms.CharField(required=False, max_length=16)
    client_email = forms.EmailField(required=False)
    provider = forms.ChoiceField(required=False, choices=[("", "All providers")] + list(Payment.Provider.choices))
    currency = forms.ChoiceField(required=False, choices=[("", "All currencies")] + list(Payment.Currency.choices))
    status = forms.ChoiceField(required=False, choices=[("", "All statuses")] + list(Payment.Status.choices))


class PaymentReportFilterForm(DateRangeFilterForm):
    provider = forms.ChoiceField(required=False, choices=[("", "All providers")] + list(Payment.Provider.choices))
    currency = forms.ChoiceField(required=False, choices=[("", "All currencies")] + list(Payment.Currency.choices))
    status = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All settled payments"),
            (Payment.Status.SUCCEEDED, "Succeeded"),
            (Payment.Status.PARTIALLY_REFUNDED, "Partially refunded"),
            (Payment.Status.REFUNDED, "Refunded"),
        ],
    )


class RefundPaymentForm(forms.Form):
    amount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
    provider_reference = forms.CharField(max_length=255)
    reason = forms.CharField(max_length=1000, widget=forms.Textarea(attrs={"rows": 4}))
    confirmation = forms.BooleanField(
        required=True,
        label="I confirm this refund was completed by the payment provider.",
    )

    def __init__(self, *args, payment, **kwargs):
        self.payment = payment
        super().__init__(*args, **kwargs)
        refundable_amount = payment.refundable_amount
        self.fields["amount"].widget.attrs["max"] = str(refundable_amount)
        self.fields["amount"].help_text = f"Remaining refundable amount: {payment.display_refundable_amount}."

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount > self.payment.refundable_amount:
            raise forms.ValidationError("Refund amount exceeds the remaining refundable amount.")
        return amount

    def clean_provider_reference(self):
        return self.cleaned_data["provider_reference"].strip()


class WriterPayoutListFilterForm(forms.Form):
    order_number = forms.CharField(required=False, max_length=16)
    writer_email = forms.EmailField(required=False)
    status = forms.ChoiceField(required=False, choices=[("", "All statuses")] + list(WriterPayout.Status.choices))


class WriterPayoutStatusForm(forms.Form):
    status = forms.ChoiceField(choices=WriterPayout.Status.choices)
    hold_reason = forms.CharField(required=False, max_length=1000, widget=forms.Textarea(attrs={"rows": 4}))
    payout_reference = forms.CharField(required=False, max_length=255)
    confirmation = forms.BooleanField(
        required=False,
        label="I confirm this payout was completed outside this application and has been reconciled.",
    )

    def __init__(self, *args, payout, **kwargs):
        self.payout = payout
        super().__init__(*args, **kwargs)
        self.fields["status"].initial = payout.status
        if payout.status == WriterPayout.Status.PAID:
            self.fields["status"].choices = [(WriterPayout.Status.PAID, "Paid")]
            self.fields["hold_reason"].disabled = True
            self.fields["payout_reference"].disabled = True
            self.fields["confirmation"].disabled = True

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        hold_reason = (cleaned.get("hold_reason") or "").strip()
        payout_reference = (cleaned.get("payout_reference") or "").strip()

        if self.payout.status == WriterPayout.Status.PAID and status != WriterPayout.Status.PAID:
            self.add_error("status", "A paid payout is immutable in the local ledger.")
        if status == WriterPayout.Status.ON_HOLD and not hold_reason:
            self.add_error("hold_reason", "Provide a reason when placing a payout on hold.")
        if status == WriterPayout.Status.PAID:
            if not payout_reference:
                self.add_error("payout_reference", "Enter the completed external transfer reference.")
            elif WriterPayout.objects.exclude(pk=self.payout.pk).filter(payout_reference=payout_reference).exists():
                self.add_error("payout_reference", "This payout reference has already been recorded.")
            if not cleaned.get("confirmation"):
                self.add_error("confirmation", "Confirm the external transfer before marking this payout paid.")
        if status != WriterPayout.Status.ON_HOLD:
            cleaned["hold_reason"] = ""
        if status != WriterPayout.Status.PAID:
            cleaned["payout_reference"] = ""
        return cleaned
