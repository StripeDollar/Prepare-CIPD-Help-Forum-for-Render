from decimal import Decimal

from django import forms
from django.forms import inlineformset_factory
from django.utils import timezone

from .models import (
    ExternalPaymentClaim,
    Invoice,
    InvoiceBusinessProfile,
    InvoiceLineItem,
    Payment,
    WriterPayout,
    amount_due_in_currency,
    validate_invoice_logo,
    validate_invoice_signature,
)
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

    def __init__(self, *args, available_providers=None, **kwargs):
        super().__init__(*args, **kwargs)
        if available_providers is not None:
            # Offer only providers whose credentials are configured, so a
            # learner never picks a method that fails after they click Pay.
            self.fields["provider"].choices = [
                choice for choice in self.fields["provider"].choices if choice[0] in available_providers
            ]
            if self.fields["provider"].choices:
                self.fields["provider"].initial = self.fields["provider"].choices[0][0]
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
    date_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    date_to = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))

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


def _address_lines(value):
    """Best-effort prefill for old free-form addresses while keeping the original saved."""
    lines = [line.strip() for line in (value or "").splitlines() if line.strip()]
    keys = ("address_line_1", "city", "postal_code", "country")
    if len(lines) == 1:
        return {keys[0]: lines[0]}
    return {key: lines[index] for index, key in enumerate(keys) if index < len(lines)}


class InvoiceBusinessProfileForm(forms.ModelForm):
    class Meta:
        model = InvoiceBusinessProfile
        fields = (
            "business_name",
            "business_address_line_1",
            "business_city",
            "business_postal_code",
            "business_country",
            "business_email",
            "business_phone",
            "tax_registration_number",
            "payment_instructions",
            "payment_terms",
            "logo",
            "signature",
            "signatory_name",
            "signatory_title",
        )
        widgets = {
            "payment_instructions": forms.Textarea(attrs={"rows": 4}),
            "logo": forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
            "signature": forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["business_name"].label = "Business Name"
        self.fields["business_address_line_1"].label = "Address Line 1"
        self.fields["business_city"].label = "City/Town"
        self.fields["business_postal_code"].label = "Postal/ZIP Code"
        self.fields["business_country"].label = "Country"
        self.fields["business_email"].label = "Business Email"
        self.fields["business_phone"].label = "Business Contact (+ Country Code)"
        self.fields["business_phone"].widget.attrs.update({"type": "tel", "placeholder": "+254 700 000 000"})
        self.fields["business_phone"].help_text = "Enter the international number with + and its country calling code."
        self.fields["tax_registration_number"].label = "Tax Registration Number"
        self.fields["payment_instructions"].label = "Payment Instructions"
        self.fields["payment_terms"].label = "Default Payment Terms"
        self.fields["business_address_line_1"].required = True
        self.fields["business_city"].required = True
        self.fields["business_country"].required = True
        self.fields["business_email"].required = True
        self.fields["logo"].help_text = "Use the supplied Skills and Business Hub mark by default, or upload a JPG, PNG, or WebP logo up to 5 MB."
        self.fields["signature"].label = "Business Signature"
        self.fields["signature"].help_text = "Upload a JPG or PNG of the business signature (up to 5 MB). It will appear on invoices created after saving."
        self.fields["signatory_name"].label = "Signed By (Full Name)"
        self.fields["signatory_name"].widget.attrs["placeholder"] = "e.g. Samson Mbugua"
        self.fields["signatory_name"].help_text = "Enter the business signatory's first and last names."
        self.fields["signatory_title"].label = "Business Title"
        self.fields["signatory_title"].help_text = "Shown after the signatory's name on the invoice."
        if self.instance and self.instance.pk:
            legacy = _address_lines(self.instance.business_address)
            for suffix, value in legacy.items():
                field_name = f"business_{suffix}"
                if not getattr(self.instance, field_name):
                    self.fields[field_name].initial = value

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("signature") and not cleaned.get("signatory_name"):
            self.add_error("signatory_name", "Enter the signatory's full name when uploading a business signature.")
        return cleaned

class InvoiceForm(forms.ModelForm):
    logo_override = forms.ImageField(
        required=False,
        label="Invoice Logo Override",
        widget=forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
        help_text="Optional. Upload a different logo for this invoice only.",
        validators=[validate_invoice_logo],
    )
    signature_override = forms.ImageField(
        required=False,
        label="Business Signature Upload",
        widget=forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png"}),
        help_text="Optional. Upload a signature for this invoice only; otherwise the saved business signature is used.",
        validators=[validate_invoice_signature],
    )

    class Meta:
        model = Invoice
        fields = (
            "business_name",
            "business_address_line_1",
            "business_city",
            "business_postal_code",
            "business_country",
            "business_email",
            "business_phone",
            "business_signatory_name",
            "business_signatory_title",
            "tax_registration_number",
            "payment_instructions",
            "payment_terms",
            "customer_name",
            "customer_address_line_1",
            "customer_city",
            "customer_postal_code",
            "customer_country",
            "customer_email",
            "issue_date",
            "due_date",
            "service_date",
            "currency",
            "discount_amount",
            "tax_rate",
            "style",
            "status",
            "notes",
        )
        widgets = {
            "payment_instructions": forms.Textarea(attrs={"rows": 3}),
            "issue_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "due_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "service_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "discount_amount": forms.NumberInput(attrs={"min": "0", "step": "0.01"}),
            "tax_rate": forms.NumberInput(attrs={"min": "0", "max": "100", "step": "0.01"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        profile = kwargs.pop("business_profile", None)
        self.business_profile = profile
        super().__init__(*args, **kwargs)
        self.fields["business_name"].label = "Business Name"
        self.fields["business_address_line_1"].label = "Seller Address Line 1"
        self.fields["business_city"].label = "Seller City/Town"
        self.fields["business_postal_code"].label = "Seller Postal/ZIP Code"
        self.fields["business_country"].label = "Seller Country"
        self.fields["business_email"].label = "Business Email"
        self.fields["business_phone"].label = "Business Contact (+ Country Code)"
        self.fields["business_phone"].widget.attrs.update({"type": "tel", "placeholder": "+254 700 000 000"})
        self.fields["business_phone"].help_text = "Enter the international number with + and its country calling code."
        self.fields["business_signatory_name"].label = "Signed By (Full Name)"
        self.fields["business_signatory_name"].widget.attrs["placeholder"] = "e.g. Samson Mbugua"
        self.fields["business_signatory_name"].help_text = "Enter the business signatory's first and last names."
        self.fields["business_signatory_title"].label = "Business Title"
        self.fields["business_signatory_title"].help_text = "Shown after the signatory's name on the invoice."
        self.fields["tax_registration_number"].label = "Tax Registration Number"
        self.fields["payment_instructions"].label = "Payment Instructions"
        self.fields["payment_terms"].label = "Payment Terms"
        self.fields["customer_name"].label = "Customer Name"
        self.fields["customer_email"].label = "Customer Email"
        self.fields["customer_address_line_1"].label = "Customer Address Line 1"
        self.fields["customer_city"].label = "Customer City/Town"
        self.fields["customer_postal_code"].label = "Customer Postal/ZIP Code"
        self.fields["customer_country"].label = "Customer Country"
        self.fields["issue_date"].label = "Invoice Date"
        self.fields["due_date"].label = "Due Date"
        self.fields["service_date"].label = "Service Date"
        self.fields["currency"].label = "Currency"
        self.fields["discount_amount"].label = "Discount Amount"
        self.fields["tax_rate"].label = "Tax Rate (%)"
        self.fields["style"].label = "Invoice Style"
        self.fields["status"].label = "Invoice Status"
        if not self.instance.pk:
            for field_name in (
                "business_address_line_1", "business_city", "business_country",
                "customer_address_line_1", "customer_city", "customer_country",
            ):
                self.fields[field_name].required = True
        if self.instance.pk:
            for prefix, legacy_field in (("business", "business_address"), ("customer", "customer_address")):
                legacy = _address_lines(getattr(self.instance, legacy_field))
                for suffix, value in legacy.items():
                    field_name = f"{prefix}_{suffix}"
                    if not getattr(self.instance, field_name):
                        self.fields[field_name].initial = value
        if not self.instance.pk or self.instance.status != Invoice.Status.SENT:
            self.fields["status"].choices = [
                choice for choice in Invoice.Status.choices if choice[0] != Invoice.Status.SENT
            ]
        if not self.instance.pk and profile:
            for field, value in {
                "business_name": profile.business_name,
                "business_address_line_1": profile.business_address_line_1,
                "business_city": profile.business_city,
                "business_postal_code": profile.business_postal_code,
                "business_country": profile.business_country,
                "business_email": profile.business_email,
                "business_phone": profile.business_phone,
                "business_signatory_name": profile.signatory_name,
                "business_signatory_title": profile.signatory_title,
                "tax_registration_number": profile.tax_registration_number,
                "payment_instructions": profile.payment_instructions,
                "payment_terms": profile.payment_terms,
            }.items():
                self.fields[field].initial = value
            legacy = _address_lines(profile.business_address)
            for suffix, value in legacy.items():
                field_name = f"business_{suffix}"
                if not self.fields[field_name].initial:
                    self.fields[field_name].initial = value
        self.order_fields(
            (
                "business_name",
                "business_address_line_1",
                "business_city",
                "business_postal_code",
                "business_country",
                "business_email",
                "business_phone",
                "signature_override",
                "business_signatory_name",
                "business_signatory_title",
                "tax_registration_number",
                "payment_instructions",
                "payment_terms",
                "customer_name",
                "customer_address_line_1",
                "customer_city",
                "customer_postal_code",
                "customer_country",
                "customer_email",
                "issue_date",
                "due_date",
                "service_date",
                "currency",
                "discount_amount",
                "tax_rate",
                "style",
                "status",
                "logo_override",
                "notes",
            )
        )

    def clean(self):
        cleaned = super().clean()
        has_signature = bool(cleaned.get("signature_override") or self.instance.business_signature)
        if not self.instance.pk and self.business_profile and self.business_profile.signature:
            has_signature = True
        if has_signature and not cleaned.get("business_signatory_name"):
            self.add_error("business_signatory_name", "Enter the signatory's full name to show it with the business signature.")
        return cleaned

class InvoiceLineItemForm(forms.ModelForm):
    class Meta:
        model = InvoiceLineItem
        fields = ("description", "quantity", "unit_price")
        widgets = {
            "description": forms.TextInput(attrs={"placeholder": "Service or deliverable"}),
            "quantity": forms.NumberInput(attrs={"min": "0.01", "step": "0.01"}),
            "unit_price": forms.NumberInput(attrs={"min": "0.01", "step": "0.01"}),
        }


InvoiceLineItemFormSet = inlineformset_factory(
    Invoice,
    InvoiceLineItem,
    form=InvoiceLineItemForm,
    extra=1,
    can_delete=True,
    min_num=1,
    validate_min=True,
)


class PaymentNoticeForm(forms.ModelForm):
    """What a learner tells us after paying an order outside the website.

    Every field is something support can match against the business account:
    the amount, currency, date, the payer's name as the bank shows it and the
    transaction reference. The receipt helps support find the payment; it is
    not treated as proof on its own.
    """

    class Meta:
        model = ExternalPaymentClaim
        fields = [
            "method",
            "amount",
            "currency",
            "paid_on",
            "payer_name",
            "transaction_reference",
            "paid_to",
            "proof",
            "note",
        ]
        labels = {
            "method": "How did you pay?",
            "amount": "Amount you sent",
            "currency": "Currency",
            "paid_on": "Date you paid",
            "payer_name": "Name on the paying account",
            "transaction_reference": "Transaction reference",
            "paid_to": "Who or which account you paid",
            "proof": "Receipt or confirmation",
            "note": "Anything else we should know",
        }
        help_texts = {
            "amount": "Enter the amount exactly as it left your account, before any fees.",
            "paid_on": "The date shown on your receipt.",
            "payer_name": "The account holder's name as your bank or app shows it. It may be different from your name.",
            "transaction_reference": "The reference, transaction ID or receipt number from your bank, app or receipt.",
            "paid_to": "For example the last 4 digits of the account, the PayPal email or the mobile money number you paid.",
            "proof": "PDF or image of the receipt, bank confirmation or app screen, up to 10 MB.",
            "note": "Optional. For example, if you paid in two parts or added the order number to the payment reference.",
        }
        widgets = {
            "paid_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "amount": forms.NumberInput(attrs={"step": "0.01", "min": "0.01", "inputmode": "decimal"}),
            "note": forms.Textarea(attrs={"rows": 3}),
            "proof": forms.ClearableFileInput(attrs={"accept": ".pdf,.jpg,.jpeg,.png,.webp,.heic"}),
        }

    def __init__(self, *args, order=None, **kwargs):
        self.order = order
        super().__init__(*args, **kwargs)
        self.fields["proof"].required = True
        self.fields["method"].choices = [("", "Choose how you paid")] + list(ExternalPaymentClaim.Method.choices)
        self.fields["paid_on"].widget.attrs["max"] = timezone.localdate().isoformat()
        if order is not None and not self.is_bound:
            self.fields["currency"].initial = order.currency
            self.fields["amount"].initial = order.total_price
            self.fields["paid_on"].initial = timezone.localdate()

    def clean_paid_on(self):
        paid_on = self.cleaned_data["paid_on"]
        if paid_on > timezone.localdate():
            raise forms.ValidationError("The payment date cannot be in the future.")
        return paid_on

    def clean_transaction_reference(self):
        reference = self.cleaned_data["transaction_reference"].strip()
        if len(reference) < 4:
            raise forms.ValidationError("Enter the full reference from your receipt.")
        return reference

    def clean_payer_name(self):
        return self.cleaned_data["payer_name"].strip()


class PaymentNoticeConfirmForm(forms.Form):
    """An administrator's record of finding the learner's money in the account."""

    currency = forms.ChoiceField(choices=Payment.Currency.choices, label="Currency received")
    amount_received = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        label="Amount received",
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )
    reference = forms.CharField(
        max_length=255,
        label="Reference in our records",
        help_text="As it appears in the bank statement or provider dashboard. It must not have been used before.",
    )
    note = forms.CharField(
        max_length=1000,
        label="How you verified it",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="For example: found in the business bank statement on 12 Dec, sender name matches.",
    )
    accept_difference = forms.BooleanField(
        required=False,
        label="Accept a different amount (for example a bank fee the business will absorb).",
    )
    found_in_account = forms.BooleanField(
        required=True,
        label="I found this payment in our bank or payment-provider account myself. I did not rely on the screenshot alone.",
    )

    def __init__(self, *args, claim=None, **kwargs):
        self.claim = claim
        super().__init__(*args, **kwargs)
        if claim is not None and not self.is_bound:
            self.fields["currency"].initial = claim.currency
            self.fields["amount_received"].initial = claim.amount
            self.fields["reference"].initial = claim.transaction_reference

    def clean_reference(self):
        return self.cleaned_data["reference"].strip()

    def clean_note(self):
        return self.cleaned_data["note"].strip()

    def clean(self):
        cleaned = super().clean()
        currency = cleaned.get("currency")
        received = cleaned.get("amount_received")
        if self.claim is None or not currency or received is None:
            return cleaned
        due = amount_due_in_currency(self.claim.order, currency)
        cleaned["amount_due"] = due
        if received != due and not cleaned.get("accept_difference"):
            self.add_error(
                "amount_received",
                (
                    f"The order costs {currency} {due:.2f} but {currency} {received:.2f} was received. "
                    "Ask the learner to pay the balance, decline the notice, or tick the box to accept the difference."
                ),
            )
        return cleaned


class PaymentNoticeRejectForm(forms.Form):
    reason = forms.CharField(
        max_length=1000,
        label="Reason the learner will see",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Say what is missing, for example: no payment with this reference has reached our account yet.",
    )

    def clean_reason(self):
        return self.cleaned_data["reason"].strip()
