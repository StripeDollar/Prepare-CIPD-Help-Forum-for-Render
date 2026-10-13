from django import forms
from django.core.exceptions import ValidationError

from accounts.models import Country, User, UserRole

from .models import Complaint, ContactRequest, Conversation, Message, QuoteRequest


class MessageForm(forms.ModelForm):
    class Meta:
        model = Message
        fields = ["body", "attachment"]
        widgets = {"body": forms.Textarea(attrs={"rows": 3})}


class ConversationRecipientField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        if user.is_administrator:
            return "Support (Admin)"
        if user.role == UserRole.WRITER:
            return f"{user.full_name} (Writer ID: {user.account_code or 'Pending'})"
        if user.role == UserRole.CLIENT:
            return f"{user.full_name} (Client ID: {user.account_code or 'Pending'})"
        return user.full_name or user.get_role_display()


class ConversationStartForm(forms.Form):
    recipient = ConversationRecipientField(queryset=User.objects.none())
    subject = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, sender, **kwargs):
        self.sender = sender
        super().__init__(*args, **kwargs)
        if sender.is_administrator:
            self.fields["recipient"].queryset = User.objects.filter(is_active=True).exclude(pk=sender.pk)
        else:
            self.fields["recipient"].queryset = User.objects.filter(role=UserRole.ADMIN, is_active=True, is_email_verified=True)


class QuoteRequestForm(forms.ModelForm):
    class Meta:
        model = QuoteRequest
        fields = ["first_name", "last_name", "email", "phone_number", "country", "word_count", "requested_pages", "course_interest", "message"]
        widgets = {"message": forms.Textarea(attrs={"rows": 5})}

    def clean_phone_number(self):
        value = self.cleaned_data["phone_number"].strip()
        if not value.startswith("+") or not value[1:].isdigit() or not 8 <= len(value) <= 15:
            raise ValidationError("Use international E.164 format, e.g. +447700900000.")
        return value

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("word_count") and not cleaned.get("requested_pages"):
            raise ValidationError("Enter either a word count or page count.")
        return cleaned


class ContactRequestForm(forms.ModelForm):
    phone_number = forms.CharField(max_length=20, required=True)
    country = forms.ChoiceField(choices=Country.choices, required=True)

    class Meta:
        model = ContactRequest
        fields = ["name", "email", "phone_number", "country", "subject", "order_number", "message"]

    def clean_phone_number(self):
        value = self.cleaned_data["phone_number"].strip()
        if not value.startswith("+") or not value[1:].isdigit() or not 8 <= len(value) <= 15:
            raise ValidationError("Use international E.164 format, e.g. +447700900000.")
        return value

    def clean_order_number(self):
        return self.cleaned_data["order_number"].strip().upper()


class QuoteRequestManagementForm(forms.ModelForm):
    class Meta:
        model = QuoteRequest
        fields = ["status", "admin_response"]
        widgets = {"admin_response": forms.Textarea(attrs={"rows": 6})}


class ContactRequestManagementForm(forms.ModelForm):
    class Meta:
        model = ContactRequest
        fields = ["status", "admin_response"]
        widgets = {"admin_response": forms.Textarea(attrs={"rows": 6})}


class ComplaintForm(forms.ModelForm):
    class Meta:
        model = Complaint
        fields = ["order", "subject", "details"]
        widgets = {"details": forms.Textarea(attrs={"rows": 7})}

    def __init__(self, *args, client, fixed_order=None, **kwargs):
        self.client = client
        self.fixed_order = fixed_order
        super().__init__(*args, **kwargs)
        self.fields["order"].queryset = client.client_orders.order_by("-created_at")
        self.fields["order"].required = False
        self.fields["order"].empty_label = "General service complaint"
        if fixed_order is not None:
            self.fields["order"].initial = fixed_order.pk
            self.fields["order"].disabled = True


class ComplaintManagementForm(forms.ModelForm):
    class Meta:
        model = Complaint
        fields = ["status", "admin_response"]
        widgets = {"admin_response": forms.Textarea(attrs={"rows": 7})}

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("status") in {Complaint.Status.RESOLVED, Complaint.Status.CLOSED} and not (cleaned.get("admin_response") or "").strip():
            self.add_error("admin_response", "Provide a response before resolving or closing a complaint.")
        return cleaned


class ComplaintListFilterForm(forms.Form):
    client_email = forms.EmailField(required=False)
    status = forms.ChoiceField(required=False, choices=[("", "All statuses")] + list(Complaint.Status.choices))
