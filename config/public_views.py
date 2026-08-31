"""Public-page views that bind the marketing site to live application data."""

import re

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse

from accounts.models import UserRole
from accounts.rate_limit import rate_limit
from catalog.data import CIPD_UNITS
from catalog.models import CourseLevel, CourseProvider, CourseUnit
from communications.forms import ContactRequestForm
from content.context_processors import site_context
from content.public_context import approved_review_context
from orders.models import (
    PUBLIC_ORDER_UPLOAD_SESSION_KEY,
    Order,
    PublicOrderUploadBatch,
)
from orders.validators import validate_uploaded_file


ASSIGNMENT_SUPPORT_PAGES = {
    "cipd": {
        "provider": "CIPD",
        "title": "CIPD Assignment Support | CIPD Help Forum",
        "meta_description": (
            "Independent CIPD assignment support for Level 3, Level 5 and Level 7 learners. "
            "Share your unit, brief, word count and deadline for a clear quote."
        ),
        "eyebrow": "Independent CIPD support",
        "heading": "CIPD assignment support shaped around your unit and brief.",
        "lead": (
            "Bring your CIPD level, unit code, assessment brief, word count and deadline together "
            "in one clear support request."
        ),
        "section_heading": "Start with the details that matter to your CIPD assessment.",
        "section_copy": (
            "A focused request helps the team understand your current people-practice unit, "
            "learning outcomes and deadline before a quote is prepared."
        ),
        "image_url": (
            "https://images.unsplash.com/photo-1556761175-b413da4baf72?"
            "auto=format&fit=crop&w=1000&q=85"
        ),
        "image_alt": "Professional learners discussing a people-practice assignment brief",
        "image_note": "Include your CIPD level, unit code and complete assessment brief.",
        "support_points": [
            "CIPD Level 3, Level 5 and Level 7 support routes.",
            "Unit-aware briefing using the code and title from your course materials.",
            "A secure space for files, messages, quotes and order updates.",
        ],
        "focus_heading": "Make your CIPD request easier to scope.",
        "focus_copy": "Clear information at the start means a clearer quotation and smoother order journey.",
        "focus_cards": [
            {
                "icon": "list-checks",
                "title": "Bring the unit brief",
                "copy": "Add the unit code, assignment question, learning outcomes and marking guidance where available.",
            },
            {
                "icon": "book-marked",
                "title": "Confirm your requirements",
                "copy": "State the word count, referencing style, deadline and any required supporting materials.",
            },
            {
                "icon": "messages-square",
                "title": "Keep the conversation together",
                "copy": "Use your account to retain files, messages, payment records and delivery updates in one place.",
            },
        ],
        "faq_items": [
            {
                "question": "Which CIPD levels can I request support for?",
                "answer": "The platform supports CIPD Level 3, Level 5 and Level 7 requests. Include your exact unit code and title so the request can be scoped accurately.",
            },
            {
                "question": "What should I include in a CIPD assignment support request?",
                "answer": "Include your level, unit, assignment brief, word count, deadline, referencing style and any marking guidance or supporting files you are permitted to share.",
            },
            {
                "question": "Is CIPD Help Forum affiliated with CIPD?",
                "answer": "No. CIPD Help Forum is an independent academic support service and is not affiliated with, approved by or endorsed by CIPD.",
            },
        ],
    },
    "cmi": {
        "provider": "CMI",
        "title": "CMI Assignment Support | CIPD Help Forum",
        "meta_description": (
            "Independent CMI assignment support for management and leadership learners. "
            "Share your level, unit, assessment brief and deadline for a clear quote."
        ),
        "eyebrow": "Independent CMI support",
        "heading": "CMI assignment support for management and leadership learners.",
        "lead": (
            "Share the exact CMI level, unit, assessment brief, word count and deadline so your "
            "support request starts with the right context."
        ),
        "section_heading": "Put your management assignment requirements in one place.",
        "section_copy": (
            "CMI requests often rely on an applied brief and precise assessment criteria. "
            "Providing these details early helps ensure the request is understood before a quote is prepared."
        ),
        "image_url": (
            "https://images.unsplash.com/photo-1556761175-4b46a572b786?"
            "auto=format&fit=crop&w=1000&q=85"
        ),
        "image_alt": "Management learners reviewing an assignment plan together",
        "image_note": "Share your CMI level, unit title and assessment requirements from the start.",
        "support_points": [
            "CMI support for management and leadership study routes.",
            "Manual unit entry when your CMI unit is not listed in the course directory.",
            "One account for secure files, messages, payments and order tracking.",
        ],
        "focus_heading": "Give your CMI brief the right context.",
        "focus_copy": "An organised request makes it easier to understand the practical setting and assessment expectations.",
        "focus_cards": [
            {
                "icon": "briefcase-business",
                "title": "Describe the management context",
                "copy": "Include the assignment task and the organisational or management setting required by your brief.",
            },
            {
                "icon": "file-text",
                "title": "Attach useful guidance",
                "copy": "Add the assessment guidance, grading criteria and files you are allowed to share with the request.",
            },
            {
                "icon": "calendar-clock",
                "title": "Set the delivery timeline",
                "copy": "Confirm the word count, deadline and preferred referencing style before continuing to a quote or order.",
            },
        ],
        "faq_items": [
            {
                "question": "Which CMI levels can I discuss?",
                "answer": "The course directory supports CMI Level 2 through Level 8. Add your exact level and unit title to ensure the request is described correctly.",
            },
            {
                "question": "Can I enter a CMI unit manually?",
                "answer": "Yes. If your unit does not appear in the suggested list, enter its code and title manually when you make the request.",
            },
            {
                "question": "Is CIPD Help Forum affiliated with CMI?",
                "answer": "No. CIPD Help Forum is an independent academic support service and is not affiliated with, approved by or endorsed by CMI.",
            },
        ],
    },
    "cips": {
        "provider": "CIPS",
        "title": "CIPS Assignment Support | CIPD Help Forum",
        "meta_description": (
            "Independent CIPS assignment support for procurement and supply learners. "
            "Share your level, unit, brief, word count and deadline for a clear quote."
        ),
        "eyebrow": "Independent CIPS support",
        "heading": "CIPS assignment support for procurement and supply learners.",
        "lead": (
            "Use one organised request to share your CIPS level, unit, assessment brief, word count, "
            "deadline and supporting documents."
        ),
        "section_heading": "Build your CIPS request around the procurement brief.",
        "section_copy": (
            "Add the scope, unit and assessment requirements from your learning materials so the support "
            "request is clear before you receive a quote."
        ),
        "image_url": (
            "https://images.unsplash.com/photo-1497366754035-f200968a6e72?"
            "auto=format&fit=crop&w=1000&q=85"
        ),
        "image_alt": "Procurement learners planning work around a table",
        "image_note": "Include your CIPS unit, procurement brief and delivery deadline.",
        "support_points": [
            "CIPS support for procurement and supply study routes.",
            "A flexible unit field for the exact code and title from your course materials.",
            "Secure dashboard access for messages, files, payment history and completed work.",
        ],
        "focus_heading": "Scope your CIPS assignment with confidence.",
        "focus_copy": "The more clearly your procurement requirements are described, the more useful the initial quote can be.",
        "focus_cards": [
            {
                "icon": "package-search",
                "title": "Identify the unit",
                "copy": "Provide your current CIPS level, unit code and title exactly as they appear in your course materials.",
            },
            {
                "icon": "clipboard-list",
                "title": "Share the assessment scope",
                "copy": "Add the task, expected learning outcomes, brief and any approved supporting documentation.",
            },
            {
                "icon": "folder-lock",
                "title": "Manage files securely",
                "copy": "Keep uploaded briefs, messages, payments and delivery files connected to your order record.",
            },
        ],
        "faq_items": [
            {
                "question": "Which CIPS levels can I discuss?",
                "answer": "The course directory supports CIPS Level 2 through Level 6. Include the precise level and unit title in your request.",
            },
            {
                "question": "What should I include in a CIPS support request?",
                "answer": "Include your level, unit code and title, assessment brief, word count, deadline, referencing style and any permitted supporting files.",
            },
            {
                "question": "Is CIPD Help Forum affiliated with CIPS?",
                "answer": "No. CIPD Help Forum is an independent academic support service and is not affiliated with, approved by or endorsed by CIPS.",
            },
        ],
    },
}


def _site_context():
    return site_context()


def _public_absolute_url(request, path):
    """Build crawlable URLs from the configured public domain, not a proxy host."""

    return f"{settings.PUBLIC_SITE_URL}{path}" if settings.PUBLIC_SITE_URL else request.build_absolute_uri(path)


def _course_unit_picker_data(course_levels):
    """Return only the curated CIPD choices used by public order entry."""

    listed_codes = {
        level: {code for code, _ in entries}
        for level, entries in CIPD_UNITS.items()
    }
    units = CourseUnit.objects.filter(
        is_active=True,
        course_level__provider=CourseProvider.CIPD,
        course_level__level__in=CIPD_UNITS,
    ).select_related("course_level")
    return {
        "levels": [
            {"id": str(level.pk), "provider": level.provider, "level": level.level}
            for level in course_levels
        ],
        "units": [
            {
                "id": str(unit.pk),
                "course_level_id": str(unit.course_level_id),
                "provider": unit.course_level.provider,
                "level": unit.course_level.level,
                "code": unit.code,
                "name": unit.name,
            }
            for unit in units
            if unit.code.upper() in listed_codes.get(unit.course_level.level, set())
        ],
    }


def _place_order_context(order_data=None):
    course_levels = CourseLevel.objects.filter(is_active=True).order_by("provider", "level")
    context = _site_context()
    context.update(
        {
            "course_levels": course_levels,
            "course_unit_picker_data": _course_unit_picker_data(course_levels),
            "order_data": order_data or {},
            "order_login_url": f"{reverse('login')}?next={reverse('orders:create')}",
        }
    )
    return context


def _validate_public_order_uploads(uploads):
    """Validate a complete public upload batch before any file is staged."""

    if len(uploads) > settings.PUBLIC_ORDER_UPLOAD_MAX_FILES:
        raise ValidationError(
            f"Add no more than {settings.PUBLIC_ORDER_UPLOAD_MAX_FILES} supporting files at one time."
        )
    total_size = sum(upload.size for upload in uploads)
    if total_size > settings.PUBLIC_ORDER_UPLOAD_MAX_TOTAL_SIZE:
        raise ValidationError("The selected supporting files are too large as a group.")

    errors = []
    for upload in uploads:
        try:
            validate_uploaded_file(upload)
        except ValidationError as error:
            errors.extend(f"{upload.name}: {message}" for message in error.messages)
    if errors:
        raise ValidationError(errors)
    return uploads


def _discard_public_upload_batch(token):
    if not token:
        return
    batch = PublicOrderUploadBatch.objects.filter(token=token).first()
    if batch is not None:
        batch.delete_with_files()


def _valid_listed_cipd_unit(course_level, unit):
    return (
        unit is not None
        and unit.course_level_id == course_level.pk
        and course_level.provider == CourseProvider.CIPD
        and unit.code.upper() in {code for code, _ in CIPD_UNITS.get(course_level.level, ())}
    )


def home(request):
    context = _site_context()
    context.update(approved_review_context())
    home_url = reverse("home")
    context.update(
        {
            "canonical_url": _public_absolute_url(request, home_url),
            "home_hero_image_url": _public_absolute_url(
                request,
                static("images/home/learner-study.jpg"),
            ),
        }
    )
    return render(request, "home.html", context)


def course_assignment_support(request, provider):
    """Render a provider-specific, crawlable assignment-support landing page."""

    provider_key = provider.lower()
    page = ASSIGNMENT_SUPPORT_PAGES.get(provider_key)
    if page is None:
        from django.http import Http404

        raise Http404("Unknown course provider")

    provider_code = page["provider"]
    support_url = reverse(f"{provider_key}_assignment_support")
    context = _site_context()
    context.update(
        {
            "page": page,
            "course_levels": CourseLevel.objects.filter(
                provider=provider_code,
                is_active=True,
            ).order_by("level"),
            "course_directory_url": reverse(
                "catalog:provider",
                kwargs={"provider": provider_code.lower()},
            ),
            "canonical_url": _public_absolute_url(request, support_url),
            "home_canonical_url": _public_absolute_url(request, reverse("home")),
        }
    )
    return render(request, "course_assignment_support.html", context)


def healthz(request):
    """A dependency-free liveness endpoint for the hosting platform."""

    return HttpResponse("ok", content_type="text/plain")


def robots(request):
    """Expose a small, environment-aware robots file for public search engines."""

    sitemap_url = _public_absolute_url(request, reverse("sitemap"))
    return HttpResponse(
        f"User-agent: *\nAllow: /\nSitemap: {sitemap_url}\n",
        content_type="text/plain",
    )


@rate_limit("public-order", limit=10, window_seconds=3600)
def place_order(request):
    """Keep public entry usable while protecting the authenticated order flow."""
    if request.user.is_authenticated and request.user.role != UserRole.CLIENT:
        messages.info(request, "Place orders with a learner account. Your current account cannot create learner orders.")
        return redirect("dashboard")
    if request.method == "POST":
        selected_level = request.POST.get("course_level", "").strip()
        course_level = None
        if selected_level.isdigit():
            course_level = CourseLevel.objects.filter(
                pk=selected_level,
                is_active=True,
            ).first()
        if not course_level:
            messages.error(request, "Choose an active course level before continuing.")
            return render(request, "place_order.html", _place_order_context(request.POST))

        selected_unit = request.POST.get("unit", "").strip()
        unit = None
        if selected_unit.isdigit():
            unit = CourseUnit.objects.filter(
                pk=selected_unit,
                is_active=True,
                course_level=course_level,
            ).first()
        manual_unit_code = request.POST.get("manual_unit_code", "").strip()[:32].upper()
        manual_unit_name = request.POST.get("manual_unit_name", "").strip()[:255]
        if unit and not _valid_listed_cipd_unit(course_level, unit):
            messages.error(request, "Choose a suggested unit or enter the unit manually.")
            return render(request, "place_order.html", _place_order_context(request.POST))
        if unit and (manual_unit_code or manual_unit_name):
            messages.error(request, "Choose a suggested unit or enter a unit manually, not both.")
            return render(request, "place_order.html", _place_order_context(request.POST))
        if not unit and not manual_unit_name:
            messages.error(request, "Select a suggested unit or enter the unit name manually.")
            return render(request, "place_order.html", _place_order_context(request.POST))

        referencing_style = request.POST.get("referencing_style", "").strip()
        if referencing_style not in Order.ReferencingStyle.values:
            messages.error(request, "Choose Harvard, APA, MLA, or Others as the referencing style.")
            return render(request, "place_order.html", _place_order_context(request.POST))

        draft = {
            key: request.POST.get(key, "").strip()[:limit]
            for key, limit in {
                "assignment_title": 255,
                "assignment_description": 10000,
                "word_count": 12,
                "deadline": 32,
                "referencing_style": 100,
                "priority": 12,
            }.items()
        }
        draft.update(
            {
                "course_type": course_level.provider,
                "course_level": str(course_level.pk),
                "unit": str(unit.pk) if unit else "",
                "manual_unit_code": manual_unit_code,
                "manual_unit_name": manual_unit_name,
                "referencing_style": referencing_style,
            }
        )
        if not draft["assignment_title"] or not draft["word_count"]:
            messages.error(request, "Add an assignment title and word count before continuing.")
            return render(request, "place_order.html", _place_order_context(request.POST))
        if not re.fullmatch(r"[1-9]\d{0,10}", draft["word_count"]):
            messages.error(request, "Enter a positive whole-word count.")
            return render(request, "place_order.html", _place_order_context(request.POST))

        uploads = request.FILES.getlist("attachments")
        try:
            _validate_public_order_uploads(uploads)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
            return render(request, "place_order.html", _place_order_context(request.POST))

        previous_upload_batch = request.session.get(PUBLIC_ORDER_UPLOAD_SESSION_KEY)
        with transaction.atomic():
            upload_batch = PublicOrderUploadBatch.create_with_uploads(uploads) if uploads else None
        request.session["pending_order_draft"] = draft
        if upload_batch is None:
            request.session.pop(PUBLIC_ORDER_UPLOAD_SESSION_KEY, None)
        else:
            request.session[PUBLIC_ORDER_UPLOAD_SESSION_KEY] = str(upload_batch.token)
        request.session.modified = True
        if previous_upload_batch:
            _discard_public_upload_batch(previous_upload_batch)
        if request.user.is_authenticated:
            if request.user.is_email_verified:
                return redirect("orders:create")
            messages.info(request, "Your brief has been saved. Verify your learner account email to continue securely.")
            return redirect("accounts:verification_pending")
        if uploads:
            messages.info(
                request,
                "Your order details and supporting files are saved for this browser. Create a learner account or log in to continue.",
            )
        else:
            messages.info(request, "Your order details are saved for this browser. Create a learner account or log in to continue.")
        register_url = reverse("register")
        return redirect(f"{register_url}?next={reverse('orders:create')}")
    if request.user.is_authenticated:
        if request.user.is_email_verified:
            return redirect("orders:create")
        messages.info(request, "Verify your learner account email before creating an order.")
        return redirect("accounts:verification_pending")
    return render(request, "place_order.html", _place_order_context())


@rate_limit("contact-request", limit=8, window_seconds=3600)
def contact(request):
    form = ContactRequestForm(request.POST or None)
    context = _site_context()
    context["canonical_url"] = _public_absolute_url(request, reverse("contact"))
    context["contact_data"] = request.POST if request.method == "POST" else {}
    if request.method == "POST" and form.is_valid():
        enquiry = form.save()
        if settings.ADMIN_EMAIL:
            send_mail(
                f"CIPD Help Forum contact: {enquiry.subject}",
                f"From: {enquiry.name} <{enquiry.email}>\nOrder: {enquiry.order_number or 'Not supplied'}\n\n{enquiry.message}",
                settings.DEFAULT_FROM_EMAIL,
                [settings.ADMIN_EMAIL],
                fail_silently=True,
            )
        messages.success(request, "Your message has been sent. We will reply by email.")
        return redirect("contact")
    if request.method == "POST":
        messages.error(request, "Please correct the highlighted contact details and try again.")
    context["contact_form"] = form
    return render(request, "contact.html", context)


def static_page(request, template_name):
    context = _site_context()
    context["canonical_url"] = _public_absolute_url(request, request.path)
    return render(request, template_name, context)
