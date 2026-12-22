from __future__ import annotations

import logging
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import PasswordResetCompleteView, PasswordResetConfirmView, PasswordResetDoneView, PasswordResetView
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Avg, Count, F, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme, urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.http import require_http_methods, require_POST

from orders.deadlines import on_time_q

from .forms import (
    AdminDeleteWriterForm,
    AdminUserProfileForm,
    AdminWriterCreateForm,
    ClientRegistrationForm,
    CloseAccountForm,
    CurrentPasswordChangeForm,
    EmailChangeConfirmationForm,
    EmailChangeRequestForm,
    EmailAuthenticationForm,
    PhoneChangeConfirmationForm,
    PhoneChangeRequestForm,
    ProfileForm,
    WriterTwoFactorCodeForm,
    WriterTwoFactorSettingsForm,
    WriterRegistrationForm,
)
from .models import (
    AccountStatus,
    EmailChangeRequest,
    EmailVerificationToken,
    PhoneChangeRequest,
    Profile,
    User,
    UserRole,
    WriterTwoFactorChallenge,
)
from .permissions import role_required
from .rate_limit import rate_limit


logger = logging.getLogger(__name__)


class VerificationEmailDeliveryError(RuntimeError):
    """Raised when an email-verification link could not be delivered."""


def _is_safe_local_url(request, url):
    return bool(
        url
        and url_has_allowed_host_and_scheme(
            url=url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    )


def _safe_next(request, fallback):
    next_url = request.POST.get("next") or request.GET.get("next")
    if _is_safe_local_url(request, next_url):
        return next_url
    return fallback


def _url_with_next(url, next_url):
    if not next_url:
        return url
    return f"{url}?{urlencode({'next': next_url})}"


def _account_flow_context(request):
    next_url = _safe_next(request, "")
    return {
        "next": next_url,
        "register_url": _url_with_next(reverse("register"), next_url),
        "client_register_url": _url_with_next(reverse("accounts:register_client"), next_url),
        "writer_register_url": reverse("accounts:register_writer"),
        "login_url": _url_with_next(reverse("login"), next_url),
    }


def _send_verification_email(request, user):
    verification_token, raw_token = EmailVerificationToken.issue(user)
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    path = reverse("accounts:verify_email", kwargs={"uidb64": uid, "token": raw_token})
    verification_url = request.build_absolute_uri(path)
    try:
        delivered = send_mail(
            "Verify your CIPD Help Forum email",
            f"Verify your email address by opening this link: {verification_url}",
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
            fail_silently=False,
        )
    except Exception as exc:
        verification_token.delete()
        raise VerificationEmailDeliveryError("Verification email could not be delivered.") from exc
    if delivered != 1:
        verification_token.delete()
        raise VerificationEmailDeliveryError("Verification email was not delivered.")


def _send_phone_change_code(user, code):
    """Send a code only to the existing verified email address."""
    delivered = send_mail(
        "Confirm your CIPD Help Forum phone-number change",
        (
            "A request was made to change the phone number on your account. "
            f"Your authentication code is: {code}\n\n"
            f"It expires in {settings.PHONE_CHANGE_CODE_TTL_MINUTES} minutes. "
            "If you did not make this request, do not share the code and consider changing your password."
        ),
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
        fail_silently=False,
    )
    if delivered != 1:
        raise RuntimeError("Phone-change code email was not delivered.")


def _send_phone_change_notice(user, old_phone_number, new_phone_number):
    """Alert the pre-existing verified mailbox after the phone is replaced."""
    delivered = send_mail(
        "Your CIPD Help Forum phone number was changed",
        (
            "Your account phone number was changed successfully.\n\n"
            f"Previous number: {old_phone_number}\n"
            f"New number: {new_phone_number}\n\n"
            "If you did not make this change, change your password and contact support immediately."
        ),
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
        fail_silently=False,
    )
    if delivered != 1:
        raise RuntimeError("Phone-change notification email was not delivered.")


def _send_email_change_code(new_email, code):
    """Deliver the one-time code only to the proposed address for verification."""

    delivered = send_mail(
        "Confirm your CIPD Help Forum email-address change",
        (
            "A request was made to use this email address for a CIPD Help Forum account. "
            f"Your authentication code is: {code}\n\n"
            f"It expires in {settings.EMAIL_CHANGE_CODE_TTL_MINUTES} minutes. "
            "If you did not request this, you can ignore this message."
        ),
        settings.DEFAULT_FROM_EMAIL,
        [new_email],
        fail_silently=False,
    )
    if delivered != 1:
        raise RuntimeError("Email-change code email was not delivered.")


def _send_email_change_notices(old_email, new_email):
    """Notify both mailboxes when the email change is actually completed."""

    old_notice = (
        "Your CIPD Help Forum account email address was changed successfully.\n\n"
        f"Previous email: {old_email}\n"
        f"New email: {new_email}\n\n"
        "If you did not make this change, reset your password and contact support immediately."
    )
    new_notice = (
        "This email address is now the contact and sign-in address for your CIPD Help Forum account.\n\n"
        f"Previous email: {old_email}\n"
        f"New email: {new_email}\n\n"
        "If you did not make this change, contact support immediately."
    )
    old_delivered = send_mail(
        "Your CIPD Help Forum email address was changed",
        old_notice,
        settings.DEFAULT_FROM_EMAIL,
        [old_email],
        fail_silently=False,
    )
    new_delivered = send_mail(
        "Your CIPD Help Forum email address is active",
        new_notice,
        settings.DEFAULT_FROM_EMAIL,
        [new_email],
        fail_silently=False,
    )
    if old_delivered != 1 or new_delivered != 1:
        raise RuntimeError("Email-change notification email was not delivered.")


def _send_writer_two_factor_code(user, code):
    """Deliver an email second factor to the writer's verified mailbox."""

    delivered = send_mail(
        "Your CIPD Help Forum sign-in code",
        (
            f"Your authentication code is: {code}\n\n"
            f"It expires in {settings.WRITER_TWO_FACTOR_CODE_TTL_MINUTES} minutes. "
            "If you did not attempt to sign in, do not share this code and consider changing your password."
        ),
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
        fail_silently=False,
    )
    if delivered != 1:
        raise RuntimeError("Two-factor authentication email was not delivered.")


def _clear_writer_two_factor_session(request):
    request.session.pop("writer_two_factor_user_id", None)
    request.session.pop("writer_two_factor_nonce", None)
    request.session.pop("writer_two_factor_next", None)


@require_http_methods(["GET", "POST"])
@rate_limit("login", limit=10, window_seconds=900)
def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = EmailAuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        if user.role == UserRole.WRITER and user.profile.two_factor_enabled:
            if not user.is_email_verified:
                # An unverified mailbox cannot serve as a trustworthy second
                # factor. Preserve the normal verification flow instead.
                login(request, user)
                messages.info(request, "Verify your email address before accessing account services.")
                return redirect("accounts:verification_pending")
            nonce = secrets.token_urlsafe(32)
            challenge, code = WriterTwoFactorChallenge.issue(user, nonce)
            try:
                _send_writer_two_factor_code(user, code)
            except Exception:
                challenge.consumed_at = timezone.now()
                challenge.save(update_fields=["consumed_at"])
                messages.error(request, "We could not send your sign-in code. Please try again later.")
                return render(request, "registration/login.html", {"form": form, **_account_flow_context(request)})
            request.session["writer_two_factor_user_id"] = user.pk
            request.session["writer_two_factor_nonce"] = nonce
            request.session["writer_two_factor_next"] = _safe_next(request, reverse("dashboard"))
            messages.info(request, "An authentication code was sent to your verified email address.")
            return redirect("accounts:writer_two_factor_verify")
        login(request, user)
        if not user.is_email_verified:
            messages.info(request, "Verify your email address before accessing account services.")
            return redirect("accounts:verification_pending")
        target = _safe_next(request, reverse("dashboard"))
        if target == reverse("orders:create") and user.role != UserRole.CLIENT:
            messages.info(request, "A learner account is required to continue an order.")
            return redirect("dashboard")
        return redirect(target)
    return render(request, "registration/login.html", {"form": form, **_account_flow_context(request)})


@require_http_methods(["GET", "POST"])
@rate_limit("writer-two-factor-confirmation", limit=10, window_seconds=900)
def writer_two_factor_verify(request):
    """Complete a writer's pending session-bound email second factor."""

    if request.user.is_authenticated:
        return redirect("dashboard")
    user_id = request.session.get("writer_two_factor_user_id")
    nonce = request.session.get("writer_two_factor_nonce")
    if not user_id or not nonce:
        messages.info(request, "Sign in with your email address and password to request a new authentication code.")
        return redirect("accounts:login")
    user = User.objects.filter(
        pk=user_id,
        role=UserRole.WRITER,
        is_active=True,
        is_email_verified=True,
    ).first()
    if user is None or not user.profile.two_factor_enabled:
        _clear_writer_two_factor_session(request)
        messages.info(request, "Sign in again to continue.")
        return redirect("accounts:login")
    form = WriterTwoFactorCodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        _, outcome = WriterTwoFactorChallenge.consume(user, nonce, form.cleaned_data["code"])
        if outcome == "confirmed":
            target = request.session.get("writer_two_factor_next") or reverse("dashboard")
            _clear_writer_two_factor_session(request)
            login(request, user)
            from audit.services import log_event

            log_event(request, "writer.two_factor_verified")
            return redirect(target)
        if outcome == "locked":
            _clear_writer_two_factor_session(request)
            form.add_error("code", "Too many incorrect codes were entered. Sign in again to request a new code.")
        else:
            form.add_error("code", "This authentication code is invalid or has expired. Request a new code.")
    return render(
        request,
        "accounts/writer_two_factor_verify.html",
        {"form": form, "code_ttl_minutes": settings.WRITER_TWO_FACTOR_CODE_TTL_MINUTES},
    )


@require_POST
@rate_limit("writer-two-factor-resend", limit=3, window_seconds=3600)
def resend_writer_two_factor_code(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    user_id = request.session.get("writer_two_factor_user_id")
    nonce = request.session.get("writer_two_factor_nonce")
    user = User.objects.filter(
        pk=user_id,
        role=UserRole.WRITER,
        is_active=True,
        is_email_verified=True,
    ).first()
    if not nonce or user is None or not user.profile.two_factor_enabled:
        _clear_writer_two_factor_session(request)
        messages.info(request, "Sign in again to request a new authentication code.")
        return redirect("accounts:login")
    challenge, code = WriterTwoFactorChallenge.issue(user, nonce)
    try:
        _send_writer_two_factor_code(user, code)
    except Exception:
        challenge.consumed_at = timezone.now()
        challenge.save(update_fields=["consumed_at"])
        messages.error(request, "We could not send your sign-in code. Please sign in again later.")
        return redirect("accounts:login")
    messages.success(request, "A new authentication code was sent. Previous codes no longer work.")
    return redirect("accounts:writer_two_factor_verify")


@require_http_methods(["GET", "POST"])
@rate_limit("admin-login", limit=5, window_seconds=900)
def admin_login_view(request):
    if request.user.is_authenticated and request.user.is_administrator:
        return redirect("dashboard:admin")
    form = EmailAuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        if not user.is_administrator:
            return HttpResponseForbidden("This sign-in is reserved for administrators.")
        login(request, user)
        return redirect("dashboard:admin")
    return render(request, "registration/admin_login.html", {"form": form})


def _alert_writer_application(writer_id):
    """Tell administrators a writer signed up; never fail the sign-up over it."""

    try:
        from communications.services import notify_writer_application

        notify_writer_application(User.objects.get(pk=writer_id))
    except Exception:
        logger.exception("Unable to send writer-application alert", extra={"writer_id": writer_id})


def _schedule_writer_approved_alert(writer_id):
    """Once an approval is saved, tell the writer they can start taking work."""

    def send():
        try:
            from communications.services import notify_writer_approved

            notify_writer_approved(User.objects.get(pk=writer_id))
        except Exception:
            logger.exception("Unable to send writer-approved alert", extra={"writer_id": writer_id})

    transaction.on_commit(send)


def _close_bids_if_writer_ineligible(writer):
    """Close open bids for a writer who can no longer take orders."""

    from orders.models import OrderBid

    if writer.role != UserRole.WRITER:
        return 0
    writer.refresh_from_db()
    return OrderBid.close_for_ineligible_writer(writer)


def _register(request, form_class, template_name):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = form_class(request.POST or None)
    flow_context = _account_flow_context(request)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save()
                _send_verification_email(request, user)
                if user.role == UserRole.WRITER:
                    transaction.on_commit(lambda writer_id=user.pk: _alert_writer_application(writer_id))
        except VerificationEmailDeliveryError:
            logger.exception("Unable to deliver registration verification email")
            messages.error(
                request,
                "We could not send a verification link, so your account was not created. Please try again later.",
            )
            return render(request, template_name, {"form": form, **flow_context})
        if flow_context["next"]:
            request.session["post_verification_next"] = flow_context["next"]
            request.session.modified = True
        login(request, user)
        messages.success(request, "Check your email for a verification link.")
        return redirect("accounts:verification_pending")
    return render(request, template_name, {"form": form, **flow_context})


@require_http_methods(["GET", "POST"])
@rate_limit("client-registration", limit=8, window_seconds=3600)
def register_client(request):
    return _register(request, ClientRegistrationForm, "accounts/register_client.html")


@require_http_methods(["GET", "POST"])
@rate_limit("writer-registration", limit=8, window_seconds=3600)
def register_writer(request):
    return _register(request, WriterRegistrationForm, "accounts/register_writer.html")


@require_http_methods(["GET"])
def registration_start(request):
    """Make the learner and writer account journeys explicit before registration."""
    if request.user.is_authenticated:
        return redirect("dashboard")
    context = _account_flow_context(request)
    context["order_resume"] = bool(request.session.get("pending_order_draft")) and context["next"] == reverse(
        "orders:create"
    )
    return render(request, "accounts/registration_start.html", context)


@login_required
def verification_pending(request):
    if request.user.is_email_verified:
        return redirect("dashboard")
    return render(request, "accounts/verification_pending.html")


@require_http_methods(["GET"])
def verify_email(request, uidb64, token):
    try:
        user_id = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=user_id)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None
    if user and EmailVerificationToken.consume(user, token):
        messages.success(request, "Your email address has been verified.")
        if request.user.is_authenticated and request.session.get("pending_order_draft") and user.role == UserRole.CLIENT:
            request.session.pop("post_verification_next", None)
            return redirect("orders:create")
        if request.user.is_authenticated:
            pending_next = request.session.pop("post_verification_next", "")
            if _is_safe_local_url(request, pending_next):
                return redirect(pending_next)
        return redirect("dashboard" if request.user.is_authenticated else "accounts:login")
    return render(
        request,
        "accounts/verification_failed.html",
        {"verification_error": "This verification link is invalid or has expired."},
        status=400,
    )


@require_POST
@login_required
@rate_limit("verification-resend", limit=5, window_seconds=3600)
def resend_verification(request):
    if not request.user.is_email_verified:
        try:
            _send_verification_email(request, request.user)
        except VerificationEmailDeliveryError:
            logger.exception("Unable to deliver verification resend email")
            return render(
                request,
                "accounts/verification_pending.html",
                {"verification_error": "We could not send a verification link. Please try again later."},
                status=503,
            )
        messages.success(request, "A new verification link has been sent.")
    return redirect("accounts:verification_pending")


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user.profile, user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Your profile has been updated.")
        return redirect("accounts:profile")
    return render(
        request,
        "accounts/profile.html",
        {
            "form": form,
            "pending_email_change": EmailChangeRequest.active_for(request.user),
            "pending_phone_change": PhoneChangeRequest.active_for(request.user),
            "writer_score": _profile_writer_score(request.user),
        },
    )


def _profile_writer_score(user):
    if user.role != UserRole.WRITER:
        return None
    from content.ratings import writer_rating

    return writer_rating(user)


@login_required
@require_http_methods(["GET", "POST"])
@rate_limit("email-change-request", limit=5, window_seconds=3600)
def request_email_change(request):
    """Stage an email update; the current address remains authoritative until OTP confirmation."""

    if not request.user.is_email_verified:
        messages.error(request, "Verify your current email address before changing it.")
        return redirect("accounts:verification_pending")

    form = EmailChangeRequestForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        change_request, code = EmailChangeRequest.issue(request.user, form.cleaned_data["new_email"])
        try:
            _send_email_change_code(change_request.new_email, code)
        except Exception:
            # Delivery is part of the challenge. A code which was not sent must
            # never remain usable.
            change_request.consumed_at = timezone.now()
            change_request.save(update_fields=["consumed_at"])
            messages.error(
                request,
                "We could not send an authentication code. Your email address has not changed; please try again later.",
            )
            return redirect("accounts:request_email_change")

        from audit.services import log_event

        # Do not attach the account object: its string representation is the
        # email address and audit metadata must not retain contact addresses.
        log_event(request, "account.email_change_requested", metadata={"code_delivery": "proposed_email"})
        messages.success(
            request,
            "An authentication code was sent to your proposed email address. Your current email remains active until you confirm it.",
        )
        return redirect("accounts:confirm_email_change")
    return render(request, "accounts/email_change_request.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
@rate_limit("email-change-confirmation", limit=10, window_seconds=900)
def confirm_email_change(request):
    if not request.user.is_email_verified:
        messages.error(request, "Verify your current email address before confirming an email-address change.")
        return redirect("accounts:verification_pending")

    pending_change = EmailChangeRequest.active_for(request.user)
    if pending_change is None:
        messages.info(request, "There is no active email-address change to confirm. Request a new change to receive a code.")
        return redirect("accounts:request_email_change")

    form = EmailChangeConfirmationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        old_email = request.user.email
        with transaction.atomic():
            change_request, outcome = EmailChangeRequest.consume(request.user, form.cleaned_data["code"])
            if change_request is None:
                if outcome == "locked":
                    form.add_error("code", "Too many incorrect codes were entered. Request a new code.")
                else:
                    form.add_error("code", "This authentication code is invalid or has expired. Request a new code.")
            elif User.objects.filter(email__iexact=change_request.new_email).exclude(pk=request.user.pk).exists():
                # Avoid swapping to an address claimed after the challenge was issued.
                form.add_error("code", "This email address is no longer available. Request a new change.")
            else:
                request.user.email = change_request.new_email
                # The proposed mailbox proved possession of the one-time code.
                request.user.is_email_verified = True
                request.user.save(update_fields=["email", "is_email_verified", "updated_at"])
                transaction.on_commit(
                    lambda old_email=old_email, new_email=change_request.new_email: _send_email_change_notices(
                        old_email,
                        new_email,
                    ),
                    robust=True,
                )

        if not form.errors:
            from audit.services import log_event

            log_event(request, "account.email_changed", metadata={"code_delivery": "proposed_email"})
            messages.success(
                request,
                "Your email address has been changed.",
            )
            return redirect("accounts:profile")
    return render(
        request,
        "accounts/email_change_confirm.html",
        {
            "form": form,
            "pending_change": pending_change,
            "email_change_code_ttl_minutes": settings.EMAIL_CHANGE_CODE_TTL_MINUTES,
            "email_change_code_max_attempts": settings.EMAIL_CHANGE_CODE_MAX_ATTEMPTS,
        },
    )


@login_required
@require_POST
@rate_limit("email-change-resend", limit=3, window_seconds=3600)
def resend_email_change_code(request):
    if not request.user.is_email_verified:
        messages.error(request, "Verify your current email address before requesting a code.")
        return redirect("accounts:verification_pending")

    pending_change = EmailChangeRequest.active_for(request.user)
    if pending_change is None:
        messages.info(request, "There is no active email-address change to resend. Start a new request.")
        return redirect("accounts:request_email_change")

    replacement_request, code = EmailChangeRequest.issue(request.user, pending_change.new_email)
    try:
        _send_email_change_code(replacement_request.new_email, code)
    except Exception:
        replacement_request.consumed_at = timezone.now()
        replacement_request.save(update_fields=["consumed_at"])
        messages.error(request, "We could not send an authentication code. Your email address has not changed; please try again later.")
        return redirect("accounts:confirm_email_change")

    from audit.services import log_event

    log_event(request, "account.email_change_code_resent", metadata={"code_delivery": "proposed_email"})
    messages.success(request, "A replacement authentication code was sent. Previous codes no longer work.")
    return redirect("accounts:confirm_email_change")


@login_required
@require_http_methods(["GET", "POST"])
@rate_limit("phone-change-request", limit=5, window_seconds=3600)
def request_phone_change(request):
    """Stage a phone update without replacing the existing contact number."""
    if not request.user.is_email_verified:
        messages.error(request, "Verify your current email address before changing your phone number.")
        return redirect("accounts:verification_pending")

    form = PhoneChangeRequestForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        change_request, code = PhoneChangeRequest.issue(request.user, form.cleaned_data["new_phone_number"])
        try:
            _send_phone_change_code(request.user, code)
        except Exception:
            # Do not leave a usable challenge when no code reached its recipient.
            change_request.consumed_at = timezone.now()
            change_request.save(update_fields=["consumed_at"])
            messages.error(request, "We could not send an authentication code. Your phone number has not changed; please try again later.")
            return redirect("accounts:request_phone_change")

        from audit.services import log_event

        log_event(
            request,
            "account.phone_change_requested",
            metadata={"code_delivery": "existing_verified_email"},
        )
        messages.success(request, "An authentication code was sent to your verified email address. Your current phone number remains active until you confirm it.")
        return redirect("accounts:confirm_phone_change")
    return render(request, "accounts/phone_change_request.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
@rate_limit("phone-change-confirmation", limit=10, window_seconds=900)
def confirm_phone_change(request):
    if not request.user.is_email_verified:
        messages.error(request, "Verify your current email address before confirming a phone-number change.")
        return redirect("accounts:verification_pending")

    pending_change = PhoneChangeRequest.active_for(request.user)
    if pending_change is None:
        messages.info(request, "There is no active phone-number change to confirm. Request a new change to receive a code.")
        return redirect("accounts:request_phone_change")

    form = PhoneChangeConfirmationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            change_request = PhoneChangeRequest.consume(request.user, form.cleaned_data["code"])
            if change_request is None:
                form.add_error("code", "This authentication code is invalid or has expired. Request a new code.")
                from audit.services import log_event

                log_event(request, "account.phone_change_code_failed")
            else:
                old_phone_number = request.user.phone_number
                request.user.phone_number = change_request.new_phone_number
                request.user.save(update_fields=["phone_number", "updated_at"])
                transaction.on_commit(
                    lambda user=request.user, old_phone_number=old_phone_number, new_phone_number=change_request.new_phone_number: _send_phone_change_notice(
                        user,
                        old_phone_number,
                        new_phone_number,
                    ),
                    robust=True,
                )

        if not form.errors:
            from audit.services import log_event

            log_event(
                request,
                "account.phone_changed",
                metadata={"code_delivery": "existing_verified_email"},
            )
            messages.success(request, "Your phone number has been changed.")
            return redirect("accounts:profile")
    return render(
        request,
        "accounts/phone_change_confirm.html",
        {
            "form": form,
            "pending_change": pending_change,
            "phone_change_code_ttl_minutes": settings.PHONE_CHANGE_CODE_TTL_MINUTES,
        },
    )


@login_required
@require_POST
@rate_limit("phone-change-resend", limit=3, window_seconds=3600)
def resend_phone_change_code(request):
    if not request.user.is_email_verified:
        messages.error(request, "Verify your current email address before requesting a code.")
        return redirect("accounts:verification_pending")

    pending_change = PhoneChangeRequest.active_for(request.user)
    if pending_change is None:
        messages.info(request, "There is no active phone-number change to resend. Start a new request.")
        return redirect("accounts:request_phone_change")

    replacement_request, code = PhoneChangeRequest.issue(request.user, pending_change.new_phone_number)
    try:
        _send_phone_change_code(request.user, code)
    except Exception:
        replacement_request.consumed_at = timezone.now()
        replacement_request.save(update_fields=["consumed_at"])
        messages.error(request, "We could not send an authentication code. Your phone number has not changed; please try again later.")
        return redirect("accounts:confirm_phone_change")

    from audit.services import log_event

    log_event(
        request,
        "account.phone_change_code_resent",
        metadata={"code_delivery": "existing_verified_email"},
    )
    messages.success(request, "A replacement authentication code was sent to your verified email address. Previous codes no longer work.")
    return redirect("accounts:confirm_phone_change")


@login_required
@require_http_methods(["GET", "POST"])
@rate_limit("password-change", limit=5, window_seconds=3600)
def change_password(request):
    form = CurrentPasswordChangeForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        # Preserve the current session after a deliberate, authenticated change.
        update_session_auth_hash(request, request.user)
        from audit.services import log_event

        log_event(request, "account.password_changed", request.user)
        messages.success(request, "Your password has been updated.")
        return redirect("accounts:change_password")
    return render(request, "accounts/change_password.html", {"form": form})


@role_required(UserRole.WRITER)
@require_http_methods(["GET", "POST"])
@rate_limit("writer-two-factor-settings", limit=5, window_seconds=3600)
def writer_security(request):
    """Writer-only security controls; changing this option needs password proof."""

    form = WriterTwoFactorSettingsForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        request.user.profile.two_factor_enabled = form.cleaned_data["enabled"]
        request.user.profile.save(update_fields=["two_factor_enabled", "updated_at"])
        from audit.services import log_event

        log_event(request, "writer.two_factor_updated", metadata={"enabled": form.cleaned_data["enabled"]})
        messages.success(
            request,
            "Email two-factor authentication is enabled." if form.cleaned_data["enabled"] else "Email two-factor authentication is disabled.",
        )
        return redirect("accounts:writer_security")
    return render(request, "accounts/writer_security.html", {"form": form})


@require_http_methods(["GET", "POST"])
@login_required
def close_account(request):
    form = CloseAccountForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = request.user
        user.close()
        user.profile.closed_at = user.updated_at
        user.profile.save(update_fields=["closed_at", "updated_at"])
        _close_bids_if_writer_ineligible(user)
        logout(request)
        messages.success(request, "Your account has been closed.")
        return redirect("home")
    return render(request, "accounts/close_account.html", {"form": form})


@require_POST
@login_required
def logout_view(request):
    logout(request)
    return redirect("home")


@login_required
def dashboard(request):
    if not request.user.is_email_verified:
        return redirect("accounts:verification_pending")
    if request.user.is_administrator:
        return redirect("dashboard:admin")
    if request.user.role == UserRole.WRITER:
        return redirect("dashboard:writer")
    return redirect("dashboard:client")


@role_required(UserRole.ADMIN)
def admin_dashboard(request):
    from audit.models import AuditLog
    from communications.models import ContactRequest, Conversation, QuoteRequest
    from content.models import Review
    from orders.models import Order
    from payments.models import Payment, PaymentRefund, totals_by_currency

    now = timezone.now()
    active_statuses = [
        Order.Status.AVAILABLE,
        Order.Status.ASSIGNED,
        Order.Status.IN_PROGRESS,
        Order.Status.AWAITING_REVIEW,
        Order.Status.REVISION,
    ]
    writers = list(
        User.objects.filter(
            role=UserRole.WRITER,
            is_active=True,
            is_email_verified=True,
            is_writer_approved=True,
        )
        .annotate(active_orders=Count("assigned_orders", filter=Q(assigned_orders__status__in=active_statuses)))
        .order_by("first_name", "last_name")
    )
    for writer in writers:
        writer.workload_percent = min(writer.active_orders * 20, 100)
    settled_payments = Payment.objects.filter(
        status__in=[
            Payment.Status.SUCCEEDED,
            Payment.Status.PARTIALLY_REFUNDED,
            Payment.Status.REFUNDED,
        ]
    )
    activity = list(AuditLog.objects.select_related("actor")[:7])
    awaiting_review = Order.objects.filter(status=Order.Status.AWAITING_REVIEW).count()
    draft_orders = Order.objects.filter(
        status=Order.Status.DRAFT,
        payment_status=Order.PaymentStatus.PENDING,
    ).count()
    # Match the writer marketplace exactly.  A stale or malformed unpaid row
    # with an available status is not ready for allocation and must not inflate
    # the dashboard queue badge.
    available_orders = Order.objects.available_to_writers().count()
    assigned_orders = Order.objects.filter(
        status__in=[Order.Status.ASSIGNED, Order.Status.IN_PROGRESS]
    ).count()
    revision_orders = Order.objects.filter(status=Order.Status.REVISION).count()
    cancelled_orders = Order.objects.filter(status=Order.Status.CANCELLED).count()
    client_count = User.objects.filter(role=UserRole.CLIENT, is_active=True).count()
    writer_count = User.objects.filter(role=UserRole.WRITER, is_active=True).count()
    from communications.models import Complaint

    open_complaints = Complaint.objects.filter(status__in=[Complaint.Status.OPEN, Complaint.Status.IN_REVIEW]).count()
    open_quotes = QuoteRequest.objects.exclude(status=QuoteRequest.Status.CLOSED).count()
    open_contacts = ContactRequest.objects.exclude(status=ContactRequest.Status.CLOSED).count()
    open_conversations = Conversation.objects.filter(is_closed=False).count()
    urgent_orders = Order.objects.filter(
        deadline__gte=now,
        deadline__lte=now + timedelta(days=1),
        status__in=active_statuses,
    ).count()
    context = {
        # Total of the "Needs attention" queue shown first on the overview.
        "attention_total": (
            draft_orders + available_orders + awaiting_review + revision_orders
            + urgent_orders + open_quotes + open_complaints
        ),
        "order_count": Order.objects.count(),
        "pending_orders": Order.objects.filter(
            status__in=[
                Order.Status.DRAFT,
                Order.Status.PAYMENT_PENDING,
                Order.Status.ASSIGNED,
                Order.Status.AWAITING_REVIEW,
            ]
        ).count(),
        "revenue_total": Payment.objects.successful().totals_by_currency(),
        "admin_metrics": {
            "revenue_by_currency": settled_payments.filter(
                paid_at__year=now.year,
                paid_at__month=now.month,
            ).totals_by_currency(),
            "active_orders": Order.objects.filter(status__in=active_statuses).count(),
            "draft_orders": draft_orders,
            "available_orders": available_orders,
            "assigned_orders": assigned_orders,
            "awaiting_review": awaiting_review,
            "revision_orders": revision_orders,
            "cancelled_orders": cancelled_orders,
            "urgent_orders": Order.objects.filter(deadline__gte=now, deadline__lte=now + timedelta(days=1), status__in=active_statuses).count(),
        },
        "business_counts": {
            "payments": Payment.objects.count(),
            "clients": client_count,
            "writers": writer_count,
            "reviews": Review.objects.count(),
            "open_complaints": open_complaints,
            "quotes": open_quotes,
            "contacts": open_contacts,
            "messages": open_conversations,
        },
        "action_queue": {
            "draft_orders": draft_orders,
            "awaiting_review": awaiting_review,
            "open_quotes": open_quotes,
            "open_contacts": open_contacts,
            "open_complaints": open_complaints,
            "urgent_orders": Order.objects.filter(
                deadline__gte=now,
                deadline__lte=now + timedelta(days=1),
                status__in=active_statuses,
            ).count(),
        },
        "recent_orders": Order.objects.select_related("client", "course_level").order_by("-created_at")[:5],
        "writer_workload": writers,
        "payment_metrics": {
            "received_by_currency": settled_payments.totals_by_currency(),
            "pending_by_currency": Payment.objects.filter(
                status__in=[Payment.Status.PENDING, Payment.Status.PROCESSING]
            ).totals_by_currency(),
            "refunds_by_currency": totals_by_currency(
                PaymentRefund.objects.all(),
                currency_field="payment__currency",
            ),
        },
        "recent_activity": [
            {
                "icon": "clipboard-list" if entry.action.startswith("order.") else "bell",
                "message": entry.action.replace(".", " ").replace("_", " ").title(),
                "created_at": entry.created_at,
            }
            for entry in activity
        ],
    }
    return render(request, "dashboard/admin_dashboard.html", context)


@role_required(UserRole.WRITER)
def writer_dashboard(request):
    from content.models import Review
    from content.ratings import writer_rating
    from orders.models import Order
    from payments.models import WriterPayout

    assigned_orders = Order.objects.for_writer(request.user).select_related("course_level", "unit")
    completed_orders = assigned_orders.filter(status=Order.Status.COMPLETED)
    pending_review_orders = assigned_orders.filter(status=Order.Status.AWAITING_REVIEW)
    revision_orders = assigned_orders.filter(status=Order.Status.REVISION)
    on_time_completed = completed_orders.filter(on_time_q()).count()
    completed_count = completed_orders.count()
    reviews = Review.objects.filter(order__assigned_writer=request.user, status=Review.Status.APPROVED)
    average_rating = reviews.aggregate(average=Avg("rating"))["average"]
    # Orders the learner has reviewed but the writer has not yet rated back.
    learners_to_rate = list(
        completed_orders.filter(review__isnull=False, writer_feedback__isnull=True)
        .select_related("course_level")
        .order_by("-completed_at")[:5]
    )
    payouts = WriterPayout.objects.for_writer(request.user)
    paid = payouts.filter(status=WriterPayout.Status.PAID).total_amount()
    pending = payouts.filter(status=WriterPayout.Status.PENDING).total_amount()
    on_hold = payouts.filter(status=WriterPayout.Status.ON_HOLD).total_amount()
    available_orders = Order.objects.available_to_writers() if request.user.can_work_on_orders else Order.objects.none()
    # Work queue: unfinished assignments, nearest deadline first, flagged when late or due within a day.
    now = timezone.now()
    active_orders = list(
        assigned_orders.filter(
            status__in=[
                Order.Status.ASSIGNED,
                Order.Status.IN_PROGRESS,
                Order.Status.REVISION,
                Order.Status.AWAITING_REVIEW,
            ]
        ).order_by(Coalesce("writer_deadline", "deadline"))[:8]
    )
    for order in active_orders:
        # Writers work to their own deadline, never the client's.
        order.writer_due = order.writer_deadline or order.deadline
        waiting_on_writer = order.status != Order.Status.AWAITING_REVIEW
        order.is_overdue = bool(order.writer_due and order.writer_due < now and waiting_on_writer)
        order.is_due_soon = bool(
            order.writer_due and not order.is_overdue and order.writer_due <= now + timedelta(hours=24) and waiting_on_writer
        )
    return render(
        request,
        "dashboard/writer_dashboard.html",
        {
            "active_orders": active_orders,
            "assigned_orders": assigned_orders[:10],
            "available_orders": available_orders.select_related("course_level", "unit")[:10],
            "writer_metrics": {
                "available_orders": available_orders.count(),
                "assigned": assigned_orders.exclude(status=Order.Status.COMPLETED).count(),
                "in_progress": assigned_orders.filter(status=Order.Status.IN_PROGRESS).count(),
                "revisions": revision_orders.count(),
                "accrued": completed_orders.aggregate(total=Sum("writer_total"))["total"] or 0,
                "pending": pending,
                "on_hold": on_hold,
            },
            "writer_finance": {
                "paid": paid,
                "pending": pending,
                "on_hold": on_hold,
            },
            "performance": {
                "completed": completed_count,
                "on_time_rate": f"{round((on_time_completed / completed_count) * 100)}%" if completed_count else "--",
                "rating": f"{average_rating:.1f}/5" if average_rating is not None else "--",
                "review_count": reviews.count(),
            },
            "writer_settings": request.user.profile,
            "writer_score": writer_rating(request.user),
            "learners_to_rate": learners_to_rate,
        },
    )


@role_required(UserRole.CLIENT)
def client_dashboard(request):
    from orders.models import Order
    from payments.models import totals_by_currency

    orders = Order.objects.for_client(request.user).select_related("course_level", "unit", "assigned_writer")
    active_statuses = [Order.Status.AVAILABLE, Order.Status.ASSIGNED, Order.Status.IN_PROGRESS, Order.Status.AWAITING_REVIEW, Order.Status.REVISION]
    unpaid_orders = orders.filter(
        payment_status=Order.PaymentStatus.PENDING,
        status__in=[Order.Status.DRAFT, Order.Status.PAYMENT_PENDING],
    )
    pending_payment_by_currency = totals_by_currency(unpaid_orders, amount_field="total_price")
    pending_payment_gbp = next(
        (entry["amount"] for entry in pending_payment_by_currency if entry["currency"] == Order.Currency.GBP),
        0,
    )
    # Order tracker: unpaid and active orders, nearest deadline first.
    tracked_orders = list(
        orders.filter(Q(status__in=active_statuses) | Q(pk__in=unpaid_orders.values("pk"))).order_by("deadline")[:6]
    )
    for order in tracked_orders:
        order.is_unpaid = order.status in (Order.Status.DRAFT, Order.Status.PAYMENT_PENDING) and (
            order.payment_status == Order.PaymentStatus.PENDING
        )
    return render(
        request,
        "dashboard/client_dashboard.html",
        {
            "orders": orders[:10],
            "tracked_orders": tracked_orders,
            "unpaid_order_list": list(unpaid_orders.order_by("deadline")[:4]),
            "review_orders": list(
                orders.filter(status=Order.Status.COMPLETED, review__isnull=True).order_by("-updated_at")[:3]
            ),
            "client_metrics": {
                "active_orders": orders.filter(status__in=active_statuses).count(),
                "completed_orders": orders.filter(status=Order.Status.COMPLETED).count(),
                # Retain the legacy GBP scalar for custom templates. The
                # dashboard itself shows the currency-separated totals.
                "pending_payment": pending_payment_gbp,
                "pending_payment_by_currency": pending_payment_by_currency,
            },
        },
    )


@role_required(UserRole.ADMIN)
def user_management(request):
    users = User.objects.exclude(pk=request.user.pk)
    role = request.GET.get("role")
    if role in UserRole.values:
        users = users.filter(role=role)
    return render(request, "accounts/user_management.html", {"users": users, "selected_role": role})


def _managed_user_queryset(request, role):
    """Build a filterable client or writer list without exposing administrator accounts."""

    related_orders = "client_orders" if role == UserRole.CLIENT else "assigned_orders"
    users = (
        User.objects.filter(role=role)
        .exclude(pk=request.user.pk)
        .select_related("profile")
        .annotate(order_count=Count(related_orders, distinct=True))
    )
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    if query:
        users = users.filter(
            Q(email__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(account_code__icontains=query)
        )
    if status in AccountStatus.values:
        users = users.filter(status=status)
    selected_approval = ""
    if role == UserRole.WRITER:
        selected_approval = request.GET.get("approval", "")
        if selected_approval == "approved":
            users = users.filter(is_writer_approved=True)
        elif selected_approval == "pending":
            users = users.filter(is_writer_approved=False)
    return users.order_by("first_name", "last_name", "email"), query, status, selected_approval


@role_required(UserRole.ADMIN)
def client_list(request):
    users, query, selected_status, _ = _managed_user_queryset(request, UserRole.CLIENT)
    return render(
        request,
        "accounts/managed_user_list.html",
        {
            "users": users,
            "managed_role": UserRole.CLIENT,
            "managed_role_label": "Clients",
            "search_query": query,
            "selected_status": selected_status,
        },
    )


@role_required(UserRole.ADMIN)
def writer_list(request):
    users, query, selected_status, selected_approval = _managed_user_queryset(request, UserRole.WRITER)
    return render(
        request,
        "accounts/managed_user_list.html",
        {
            "users": users,
            "managed_role": UserRole.WRITER,
            "managed_role_label": "Writers",
            "search_query": query,
            "selected_status": selected_status,
            "selected_approval": selected_approval,
        },
    )


def _get_managed_user(user_id):
    return get_object_or_404(
        User.objects.select_related("profile"),
        pk=user_id,
        role__in=[UserRole.CLIENT, UserRole.WRITER],
    )


@role_required(UserRole.ADMIN)
def user_detail(request, user_id):
    from orders.models import Order
    from payments.models import Payment

    account = _get_managed_user(user_id)
    if account.role == UserRole.CLIENT:
        orders = Order.objects.for_client(account).select_related("course_level", "unit", "assigned_writer")
        payments = Payment.objects.filter(client=account).select_related("order")
    else:
        orders = Order.objects.for_writer(account).select_related("client", "course_level", "unit")
        payments = Payment.objects.none()
    active_statuses = [
        Order.Status.AVAILABLE,
        Order.Status.ASSIGNED,
        Order.Status.IN_PROGRESS,
        Order.Status.AWAITING_REVIEW,
        Order.Status.REVISION,
    ]
    order_count = orders.count()
    active_order_count = orders.filter(status__in=active_statuses).count()
    completed_orders = orders.filter(status=Order.Status.COMPLETED, completed_at__isnull=False)
    completed_order_count = completed_orders.count()
    from content.ratings import client_rating, writer_rating

    writer_performance = None
    account_writer_rating = writer_rating(account) if account.role == UserRole.WRITER else None
    account_client_rating = client_rating(account) if account.role == UserRole.CLIENT else None
    if account.role == UserRole.WRITER:
        on_time_count = completed_orders.filter(on_time_q()).count()
        writer_performance = {
            "on_time_count": on_time_count,
            "on_time_percent": round((on_time_count / completed_order_count) * 100) if completed_order_count else 0,
            "completion_percent": round((completed_order_count / order_count) * 100) if order_count else 0,
            "completed_value": completed_orders.aggregate(total=Sum("writer_total"))["total"] or 0,
        }
    return render(
        request,
        "accounts/admin_user_detail.html",
        {
            "account": account,
            "orders": orders[:25],
            "payments": payments[:25],
            "order_count": order_count,
            "active_order_count": active_order_count,
            "completed_order_count": completed_order_count,
            "payment_count": payments.count(),
            "writer_performance": writer_performance,
            "account_writer_rating": account_writer_rating,
            "account_client_rating": account_client_rating,
        },
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def user_edit(request, user_id):
    account = _get_managed_user(user_id)
    profile, _ = Profile.objects.get_or_create(user=account)
    form = AdminUserProfileForm(request.POST or None, instance=profile, user=account)
    if request.method == "POST" and form.is_valid():
        previous_email = account.email
        previous_email_verified = account.is_email_verified
        was_approved = account.is_writer_approved
        profile = form.save()
        verification_delivery_failed = False
        if form.email_changed:
            try:
                _send_verification_email(request, account)
            except VerificationEmailDeliveryError:
                logger.exception("Unable to deliver administrator-initiated email verification")
                verification_delivery_failed = True
                # Do not strand the account on an unverified or mistyped
                # replacement address when its verification message fails.
                account.email = previous_email
                account.is_email_verified = previous_email_verified
                account.save(update_fields=["email", "is_email_verified", "updated_at"])
        if account.role == UserRole.WRITER:
            # Removed approval, an unverified new email or a suspension ends
            # marketplace access, so open bids close instead of waiting forever.
            closed_bids = _close_bids_if_writer_ineligible(account)
            if closed_bids:
                messages.info(
                    request,
                    f"{closed_bids} open bid{'s' if closed_bids != 1 else ''} from this writer {'were' if closed_bids != 1 else 'was'} closed because they can no longer take orders.",
                )
            if not was_approved and account.can_work_on_orders:
                _schedule_writer_approved_alert(account.pk)
        from audit.services import log_event

        log_event(
            request,
            "account.admin_updated",
            account,
            {"role": account.role, "email_changed": form.email_changed and not verification_delivery_failed},
        )
        if form.email_changed and verification_delivery_failed:
            messages.warning(
                request,
                "Other account details were updated, but the email address was kept unchanged because its verification message was not delivered.",
            )
        elif form.email_changed:
            messages.success(request, "Account details were updated. A verification link was sent to the new email address.")
        else:
            messages.success(request, "Account profile and settings have been updated.")
        return redirect("accounts:user_detail", user_id=account.pk)
    return render(
        request,
        "accounts/admin_user_form.html",
        {"form": form, "account": account, "page_title": f"Edit {account.full_name or account.email}"},
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def writer_create(request):
    form = AdminWriterCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        writer = form.save()
        verification_delivery_failed = False
        if not writer.is_email_verified:
            try:
                _send_verification_email(request, writer)
            except VerificationEmailDeliveryError:
                logger.exception("Unable to deliver writer verification email")
                verification_delivery_failed = True
        from audit.services import log_event

        log_event(request, "writer.created", writer, {"approved": writer.is_writer_approved})
        if writer.can_work_on_orders:
            _schedule_writer_approved_alert(writer.pk)
        if verification_delivery_failed:
            messages.warning(
                request,
                "Writer account created, but we could not send a verification link. The writer can request a new link after email delivery is available.",
            )
        else:
            messages.success(request, "Writer account created.")
        return redirect("accounts:user_detail", user_id=writer.pk)
    return render(
        request,
        "accounts/admin_user_form.html",
        {"form": form, "account": None, "page_title": "Add writer"},
    )


def _writer_deletion_blockers(writer):
    """Do not silently destroy accounts that have operational or protected history."""

    checks = {
        "assigned orders": writer.assigned_orders.exists(),
        "order bids": writer.order_bids.exists(),
        "uploaded order files": writer.order_uploads.exists(),
        "submitted work": writer.order_submissions.exists(),
        "reviewed submissions": writer.reviewed_submissions.exists(),
        "sent messages": writer.sent_messages.exists(),
        "created conversations": writer.created_conversations.exists(),
        "portfolio items": writer.portfolio_items.exists(),
        "blog posts": writer.blog_posts.exists(),
    }
    return [label for label, exists in checks.items() if exists]


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def writer_delete(request, user_id):
    writer = get_object_or_404(User.objects.select_related("profile"), pk=user_id, role=UserRole.WRITER)
    blockers = _writer_deletion_blockers(writer)
    form = AdminDeleteWriterForm(request.POST or None)
    if request.method == "POST" and not blockers and form.is_valid():
        writer_label = writer.full_name or writer.email
        from audit.services import log_event

        log_event(request, "writer.deleted", writer, {"email": writer.email})
        writer.delete()
        messages.success(request, f"Writer account {writer_label} was deleted.")
        return redirect("accounts:writer_list")
    if request.method == "POST" and blockers:
        messages.error(request, "This writer cannot be deleted while operational history remains.")
    return render(
        request,
        "accounts/admin_writer_delete.html",
        {"writer": writer, "blockers": blockers, "form": form},
    )


@role_required(UserRole.ADMIN)
def activity(request):
    from audit.models import AuditLog
    from communications.models import ContactRequest, QuoteRequest

    recent_activity = AuditLog.objects.select_related("actor")[:100]
    return render(
        request,
        "accounts/activity.html",
        {
            "recent_activity": recent_activity,
            "new_quote_count": QuoteRequest.objects.filter(status=QuoteRequest.Status.NEW).count(),
            "open_contact_count": ContactRequest.objects.exclude(status=ContactRequest.Status.CLOSED).count(),
            "unapproved_writer_count": User.objects.filter(
                role=UserRole.WRITER,
                is_active=True,
                is_email_verified=True,
                is_writer_approved=False,
            ).count(),
        },
    )


@role_required(UserRole.ADMIN)
@require_POST
def approve_writer(request, user_id):
    writer = get_object_or_404(User, pk=user_id, role=UserRole.WRITER)
    if not writer.is_email_verified:
        messages.error(request, "A writer must verify their email before approval.")
    else:
        writer.is_writer_approved = True
        writer.writer_approved_at = timezone.now()
        writer.save(update_fields=["is_writer_approved", "writer_approved_at", "updated_at"])
        _schedule_writer_approved_alert(writer.pk)
        from audit.services import log_event

        log_event(request, "writer.approved", writer)
        messages.success(request, "Writer approved.")
    return redirect(_safe_next(request, reverse("accounts:user_management")))


@role_required(UserRole.ADMIN)
@require_POST
def set_account_status(request, user_id, status):
    user = get_object_or_404(User, pk=user_id)
    allowed_statuses = {"active", "suspended", "closed"}
    if status not in allowed_statuses or user.is_administrator:
        return HttpResponseForbidden("This account status change is not permitted.")
    user.status = status
    user.is_active = status == AccountStatus.ACTIVE
    user.save(update_fields=["status", "is_active", "updated_at"])
    profile, _ = Profile.objects.get_or_create(user=user)
    if status == AccountStatus.CLOSED:
        profile.closed_at = timezone.now()
    elif status == AccountStatus.ACTIVE:
        profile.closed_at = None
    profile.save(update_fields=["closed_at", "updated_at"])
    from audit.services import log_event

    log_event(request, "account.status_changed", user, {"status": status})
    messages.success(request, "Account status updated.")
    return redirect(_safe_next(request, reverse("accounts:user_management")))


@role_required(UserRole.ADMIN)
@require_POST
def send_password_reset(request, user_id):
    user = get_object_or_404(User, pk=user_id)
    if user.is_administrator:
        return HttpResponseForbidden("Administrator password resets must be initiated by the administrator.")
    if not user.is_active:
        messages.error(request, "Activate this account before sending a password reset email.")
        return redirect(_safe_next(request, reverse("accounts:user_detail", kwargs={"user_id": user.pk})))
    reset_form = PasswordResetForm({"email": user.email})
    if reset_form.is_valid():
        reset_form.save(
            request=request,
            use_https=request.is_secure(),
            email_template_name="registration/password_reset_email.txt",
            subject_template_name="registration/password_reset_subject.txt",
        )
        from audit.services import log_event

        log_event(request, "account.password_reset_sent", user)
        messages.success(request, "Password reset email sent.")
    return redirect(_safe_next(request, reverse("accounts:user_detail", kwargs={"user_id": user.pk})))


@method_decorator(rate_limit("password-reset", limit=5, window_seconds=3600), name="dispatch")
class AccountPasswordResetView(PasswordResetView):
    template_name = "registration/password_reset_form.html"
    email_template_name = "registration/password_reset_email.txt"
    subject_template_name = "registration/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:password_reset_done")


class AccountPasswordResetDoneView(PasswordResetDoneView):
    template_name = "registration/password_reset_done.html"


class AccountPasswordResetConfirmView(PasswordResetConfirmView):
    template_name = "registration/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")


class AccountPasswordResetCompleteView(PasswordResetCompleteView):
    template_name = "registration/password_reset_complete.html"
