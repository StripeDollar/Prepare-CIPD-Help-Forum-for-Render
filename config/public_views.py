"""Public-page views that bind the marketing site to live application data."""

import re
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse

from accounts.models import UserRole
from accounts.rate_limit import rate_limit
from catalog.data import CIPD_UNITS
from catalog.level_pages import level_has_units
from catalog.models import CourseLevel, CourseProvider, CourseUnit, VALID_LEVELS
from communications.forms import ContactRequestForm
from content.context_processors import site_context
from content.public_context import approved_review_context
from orders.models import (
    PUBLIC_ORDER_UPLOAD_SESSION_KEY,
    Order,
    PublicOrderUploadBatch,
)
from orders.validators import validate_uploaded_file

from .qualification_guides import QUALIFICATION_GUIDES, study_focus_for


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


# These routes are deliberately separate public landing experiences rather than
# catalogue-only views.  The level lists remain visible even while an
# administrator is still building the corresponding catalogue records.
COURSE_LANDING_PAGES = {
    "cipd": {
        "template": "course_landing_cipd.html",
        "levels": (
            (3, "Build a clear foundation in people practice and work from the exact unit brief."),
            (5, "Develop applied people-practice work with evidence, context and a realistic plan."),
            (7, "Structure advanced people-practice research, analysis and strategic recommendations."),
        ),
    },
    "cmi": {
        "template": "course_landing_cmi.html",
        "levels": (
            (2, "Start with practical management knowledge and a clearly defined assignment task."),
            (3, "Connect day-to-day management responsibilities to the assessment criteria."),
            (4, "Develop management practice with a well-organised evidence and action plan."),
            (5, "Apply leadership and management ideas to the organisational context in your brief."),
            (6, "Build a focused response around strategy, professional practice and analysis."),
            (7, "Frame senior-management work with critical evaluation and confident recommendations."),
            (8, "Plan executive-level work around the precise outcomes and evidence in the brief."),
        ),
    },
    "cips": {
        "template": "course_landing_cips.html",
        "levels": (
            (2, "Begin your procurement and supply learning route with a well-scoped brief."),
            (3, "Connect your unit requirements to practical procurement and supply decisions."),
            (4, "Develop a structured response using the exact assessment scope and unit materials."),
            (5, "Bring strategic procurement thinking, evidence and practical context together."),
            (6, "Frame advanced procurement and supply work around critical analysis and outcomes."),
        ),
    },
}


# Keep each qualification collection independently indexable while sharing the
# same source-aware guide data and order-prefill behavior.
QUALIFICATION_GUIDE_PAGES = {
    "cipd": {
        "provider": "CIPD",
        "label": "CIPD Assessment Units",
        "route_name": "cipd_assessment_units",
        "title": "CIPD Assessment Units | CIPD Help Forum",
        "meta_description": (
            "Browse CIPD Level 3, Level 5 and Level 7 assessment units, with unit codes, titles "
            "and concise study-focus guidance."
        ),
        "heading": "CIPD assessment units",
        "lead": (
            "Explore the CIPD unit for your current course, review a practical study focus, "
            "then continue with your exact assessment brief."
        ),
    },
    "cmi": {
        "provider": "CMI",
        "label": "CMI Assessment Units",
        "route_name": "cmi_assessment_units",
        "title": "CMI Assessment Units | CIPD Help Forum",
        "meta_description": (
            "Browse CMI management and leadership assessment units, with unit codes, titles and "
            "concise study-focus guidance for Levels 3, 5 and 7."
        ),
        "heading": "CMI assessment units",
        "lead": (
            "Explore the CMI management and leadership unit for your current course, review a "
            "practical study focus, then continue with your exact assessment brief."
        ),
    },
    "cips": {
        "provider": "CIPS",
        "label": "CIPS Assignment Modules",
        "route_name": "cips_assignment_modules",
        "title": "CIPS Assignment Modules | CIPD Help Forum",
        "meta_description": (
            "Browse CIPS procurement and supply assignment modules, with module codes, titles and "
            "concise study-focus guidance for Levels 2 to 6."
        ),
        "heading": "CIPS assignment modules",
        "lead": (
            "Explore the CIPS procurement and supply module for your current course, review a "
            "practical study focus, then continue with your exact assessment brief."
        ),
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


def _place_order_context(order_data=None, *, order_errors=None, order_non_field_errors=None):
    course_levels = CourseLevel.objects.filter(is_active=True).order_by("provider", "level")
    order_errors = order_errors or {}
    order_non_field_errors = order_non_field_errors or []
    context = _site_context()
    context.update(
        {
            "course_levels": course_levels,
            "course_unit_picker_data": _course_unit_picker_data(course_levels),
            "order_data": order_data or {},
            "order_errors": order_errors,
            "order_non_field_errors": order_non_field_errors,
            "order_has_errors": bool(order_errors or order_non_field_errors),
            "order_login_url": f"{reverse('login')}?next={reverse('orders:create')}",
        }
    )
    return context


def _public_order_prefill(request):
    """Safely carry a selected public guide row into the public order form."""

    provider = request.GET.get("provider", "").strip().upper()
    level_value = request.GET.get("level", "").strip()
    unit_code = request.GET.get("unit", "").strip().upper()[:32]
    unit_name = request.GET.get("unit_name", "").strip()[:255]
    if provider not in CourseProvider.values or not level_value.isdigit():
        return {}

    level_number = int(level_value)
    if level_number not in VALID_LEVELS.get(provider, set()):
        return {}

    order_data = {"course_type": provider}
    course_level = CourseLevel.objects.filter(
        provider=provider,
        level=level_number,
        is_active=True,
    ).only("pk").first()
    if course_level:
        order_data["course_level"] = str(course_level.pk)
    if unit_name:
        order_data["manual_unit_name"] = unit_name
    if unit_code:
        order_data["manual_unit_code"] = unit_code
    return order_data


def _render_place_order_errors(request, order_data, *, errors=None, non_field_errors=None):
    """Re-render the public brief with accessible, field-level feedback."""

    errors = errors or {}
    if errors and not non_field_errors:
        non_field_errors = ["Please correct the highlighted fields and try again."]
    return render(
        request,
        "place_order.html",
        _place_order_context(
            order_data,
            order_errors=errors,
            order_non_field_errors=non_field_errors,
        ),
    )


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
            "provider_bodies": _home_provider_bodies(),
        }
    )
    return render(request, "home.html", context)


def _home_provider_bodies():
    """CIPD, CMI and CIPS provider summaries for the homepage teaser cards."""

    from .learning_centres import provider_directory

    teaser_images = {"cipd": "cipd-discussion", "cmi": "cmi-team", "cips": "cips-notes"}
    return [dict(body, teaser_image=teaser_images[body["key"]]) for body in provider_directory()]


def course_assignment_support(request, provider):
    """Render a provider-specific, crawlable course home page."""

    provider_key = provider.lower()
    page = ASSIGNMENT_SUPPORT_PAGES.get(provider_key)
    if page is None:
        raise Http404("Unknown course provider")

    provider_code = page["provider"]
    landing = COURSE_LANDING_PAGES[provider_key]
    support_url = reverse(f"{provider_key}_assignment_support")
    course_directory_url = reverse(
        "catalog:provider",
        kwargs={"provider": provider_code.lower()},
    )
    active_levels = list(
        CourseLevel.objects.filter(
            provider=provider_code,
            is_active=True,
        ).order_by("level")
    )
    active_levels_by_number = {course_level.level: course_level for course_level in active_levels}
    landing_levels = []
    for number, summary in landing["levels"]:
        course_level = active_levels_by_number.get(number)
        landing_levels.append(
            {
                "number": number,
                "route_label": f"{provider_code} Level {number}",
                "display_name": course_level.display_name if course_level else f"{provider_code} Level {number}",
                "summary": summary,
                "detail_url": (
                    course_level.get_absolute_url()
                    if course_level
                    else course_directory_url
                ),
                "has_catalogue_record": course_level is not None,
                "has_units": course_level is not None and level_has_units(course_level),
            }
        )
    context = _site_context()
    context.update(
        {
            "page": page,
            "course_levels": active_levels,
            "course_directory_url": course_directory_url,
            "landing_levels": landing_levels,
            "canonical_url": _public_absolute_url(request, support_url),
            "home_canonical_url": _public_absolute_url(request, reverse("home")),
        }
    )
    return render(request, landing["template"], context)


def international_assignment_support(request):
    """Explain how learners in the supported regions can use the online service."""

    country_groups = [
        {
            "region": "United Kingdom and Ireland",
            "countries": ["United Kingdom", "Ireland"],
            "copy": "Share your current course level, unit and assessment brief. Quotes and order updates stay together in your secure account.",
        },
        {
            "region": "Europe",
            "countries": ["Belgium", "Cyprus", "Greece"],
            "copy": "Online requests are welcome from learners in Europe. Choose a supported checkout currency and include your deadline and time zone in the brief.",
        },
        {
            "region": "Gulf countries",
            "countries": [
                "United Arab Emirates",
                "Saudi Arabia",
                "Qatar",
                "Bahrain",
                "Oman",
                "Kuwait",
            ],
            "copy": "Use the same secure online order and messaging process from across the Gulf. Include the assessment criteria and your local deadline when requesting a quote.",
        },
        {
            "region": "Middle East and North Africa",
            "countries": ["Egypt", "Jordan", "Lebanon"],
            "copy": "Learners can submit a course brief online and keep files, messages and order updates together in one account.",
        },
        {
            "region": "South Asia",
            "countries": ["Pakistan", "India"],
            "copy": "Share the exact course level, unit title and deadline from your local time zone when starting a support request.",
        },
        {
            "region": "Australia",
            "countries": ["Australia"],
            "copy": "Submit your unit and full brief online, and state the deadline with its time zone so the request can be understood clearly.",
        },
    ]
    target_countries = [
        country for group in country_groups for country in group["countries"]
    ]
    page = {
        "title": "International CIPD, CMI & CIPS Assignment Support | CIPD Help Forum",
        "meta_description": (
            "Online CIPD, CMI and CIPS assignment support for learners in the UK, Ireland, Europe, "
            "Australia, Gulf countries, India, Pakistan and the Middle East."
        ),
        "heading": "Online CIPD, CMI and CIPS support for international learners.",
        "lead": (
            "Learners in the United Kingdom, Europe, Australia, the Gulf, South Asia and the Middle East "
            "can share a course brief, request a quote and manage files and updates online."
        ),
    }
    page_url = reverse("international_assignment_support")
    context = _site_context()
    context.update(
        {
            "page": page,
            "country_groups": country_groups,
            "target_countries": target_countries,
            "canonical_url": _public_absolute_url(request, page_url),
            "home_canonical_url": _public_absolute_url(request, reverse("home")),
        }
    )
    return render(request, "international_assignment_support.html", context)


def _public_qualification_guide(guide):
    """Decorate one static guide with page-safe action URLs and study notes."""

    guide_data = {
        key: value
        for key, value in guide.items()
        if key != "levels"
    }
    guide_data["anchor"] = guide["provider"].lower()
    guide_data["levels"] = []
    active_levels = {
        course_level.level: course_level.get_absolute_url()
        for course_level in CourseLevel.objects.filter(provider=guide["provider"], is_active=True)
    }
    for level in guide["levels"]:
        level_data = {key: value for key, value in level.items() if key != "entries"}
        level_data["anchor"] = f"{guide_data['anchor']}-level-{level['level']}"
        level_data["page_url"] = active_levels.get(level["level"], "")
        level_data["entries"] = []
        for entry in level["entries"]:
            order_query = urlencode(
                {
                    "provider": guide["provider"],
                    "level": level["level"],
                    "unit": entry["code"],
                    "unit_name": entry["title"],
                }
            )
            level_data["entries"].append(
                {
                    **entry,
                    "study_focus": study_focus_for(guide["provider"], entry["title"]),
                    "order_url": f"{reverse('place_order')}?{order_query}",
                }
            )
        guide_data["levels"].append(level_data)
    return guide_data


def _qualification_guide_context(request, provider):
    """Build the shared SEO context for one independently indexable guide."""

    provider_key = provider.lower()
    page = QUALIFICATION_GUIDE_PAGES.get(provider_key)
    source_guide = next(
        (guide for guide in QUALIFICATION_GUIDES if guide["provider"].lower() == provider_key),
        None,
    )
    if page is None or source_guide is None:
        raise Http404("Unknown qualification guide")

    page_url = reverse(page["route_name"])
    context = _site_context()
    context.update(
        {
            "page": page,
            "guide": _public_qualification_guide(source_guide),
            "canonical_url": _public_absolute_url(request, page_url),
            "home_canonical_url": _public_absolute_url(request, reverse("home")),
            "what_we_do_canonical_url": _public_absolute_url(request, reverse("what_we_do")),
        }
    )
    return context


def what_we_do(request):
    """Public directory for independently indexable qualification guides."""

    page_url = reverse("what_we_do")
    page = {
        "title": "What We Do | CIPD, CMI and CIPS Assignment Guides | CIPD Help Forum",
        "meta_description": (
            "Choose a dedicated guide for CIPD assessment units, CMI assessment units or CIPS assignment "
            "modules, with a direct page for each qualification provider."
        ),
        "heading": "Find your CIPD, CMI or CIPS guide.",
        "lead": (
            "Choose a dedicated provider guide to find your unit or module, review a practical study "
            "focus, then continue with your exact assessment brief."
        ),
    }
    context = _site_context()
    context.update(
        {
            "page": page,
            "canonical_url": _public_absolute_url(request, page_url),
            "home_canonical_url": _public_absolute_url(request, reverse("home")),
        }
    )
    return render(request, "what_we_do.html", context)


def learning_centres(request):
    """Course providers for CIPD, CMI and CIPS, each awarding body on its own tab."""

    from .learning_centres import LAST_CHECKED, provider_directory

    page_url = reverse("learning_centres")
    page = {
        "title": "CIPD, CMI and CIPS Course Providers: UK and Middle East",
        "meta_description": (
            "Find CIPD, CMI and CIPS study centres in the UK, UAE, Saudi Arabia, Qatar, Bahrain "
            "and Oman, with links to each awarding body's official finder."
        ),
        "heading": "Find a CIPD, CMI or CIPS course provider.",
        "lead": (
            "Each awarding body approves its own study centres. Choose CIPD, CMI or CIPS to see providers "
            "in the UK and the Middle East, then confirm the centre on the official finder."
        ),
    }
    context = _site_context()
    context.update(
        {
            "page": page,
            "bodies": provider_directory(),
            "last_checked": LAST_CHECKED,
            "canonical_url": _public_absolute_url(request, page_url),
            "home_canonical_url": _public_absolute_url(request, reverse("home")),
        }
    )
    return render(request, "learning_centres.html", context)


def qualification_guide(request, provider):
    """Render one standalone CIPD, CMI or CIPS qualification guide."""

    return render(
        request,
        "qualification_guide.html",
        _qualification_guide_context(request, provider),
    )


def healthz(request):
    """A dependency-free liveness endpoint for the hosting platform."""

    return HttpResponse("ok", content_type="text/plain")


_FAVICON_PATH = settings.BASE_DIR / "static" / "favicon.ico"


def favicon(request):
    """Serve the site icon at /favicon.ico for pages and files that do not link one."""

    try:
        data = _FAVICON_PATH.read_bytes()
    except OSError:
        raise Http404("No site icon.")
    response = HttpResponse(data, content_type="image/x-icon")
    response["Cache-Control"] = "public, max-age=86400"
    return response


def robots(request):
    """Expose a crawl-permissive robots file for the canonical public site."""

    sitemap_url = _public_absolute_url(request, reverse("sitemap"))
    response = HttpResponse(
        (
            "# Public pages and linked assets are available to search crawlers.\n"
            "# Private and transactional routes carry noindex response headers.\n"
            f"# A plain-text site guide for AI answer engines: {_public_absolute_url(request, reverse('llms_txt'))}\n"
            "User-agent: *\n"
            "Allow: /\n"
            f"Sitemap: {sitemap_url}\n"
        ),
        content_type="text/plain; charset=utf-8",
    )
    response["Cache-Control"] = "public, max-age=3600"
    response["X-Content-Type-Options"] = "nosniff"
    return response


LLMS_ARTICLE_LIMIT = 30


def _llms_article_lines(request):
    """Latest published Learning Hub articles for llms.txt, newest first."""

    from content.models import BlogPost, PublicationStatus

    posts = list(
        BlogPost.objects.filter(status=PublicationStatus.PUBLISHED)
        .select_related("course_level", "unit")
        .order_by("-published_at", "-pk")[:LLMS_ARTICLE_LIMIT]
    )
    if not posts:
        return []
    lines = ["## Learning Hub articles", ""]
    for post in posts:
        url = _public_absolute_url(request, post.get_absolute_url())
        details = [part for part in (post.document_label(), (post.excerpt or "").strip()) if part]
        title = " ".join(post.title.split()).replace("]", ")").replace("[", "(")
        note = " ".join(" — ".join(details).split()) or "article"
        lines.append(f"- [{title}]({url}): {note}")
    lines.append("")
    return lines


def llms_txt(request):
    """A plain-text guide to the public site for AI answer engines (llmstxt.org format)."""

    from orders.models import PricingConfiguration

    pricing = PricingConfiguration.current()
    site = _site_context()
    support_email = site.get("support_email") or "support@cipdhelpforum.com"

    def link(name, route, note, **kwargs):
        return f"- [{name}]({_public_absolute_url(request, reverse(route, kwargs=kwargs or None))}): {note}"

    lines = [
        "# CIPD Help Forum",
        "",
        "> Independent academic writing support for learners studying CIPD (Level 3, 5 and 7), "
        "CMI (Level 2 to 8) and CIPS (Level 2 to 6) qualifications. Learners request a quote, "
        "place an order with their brief, pay on a secure hosted checkout, and receive work "
        "checked by the team before delivery.",
        "",
        "CIPD Help Forum is not affiliated with, approved by or endorsed by CIPD, CMI or CIPS.",
        "",
        "## Pricing",
        "",
        f"- One page is {pricing.words_per_page} words.",
        f"- Rates per page: \u00a3{pricing.gbp_price_per_page} (GBP), \u20ac{pricing.eur_price_per_page} (EUR), "
        f"${pricing.usd_price_per_page} (USD). The price is fixed on the order when it is placed.",
        "",
        "## How ordering and payment work",
        "",
        "1. Get a price from the quote calculator, then place an order with the brief and files.",
        "2. Pay on a secure checkout hosted by Stripe or Paystack. Card details never reach this site.",
        "3. The order is confirmed only after the payment provider verifies the payment; a receipt is issued.",
        "   Learners who pay another way arranged with support (for example a bank transfer) report the payment "
        "from their order page; the order is confirmed once the team finds the money in its account.",
        "4. A subject writer completes the work, the team checks it, and it is delivered to the order page.",
        "5. Learners can request a revision, then leave a review once the order is complete.",
        "",
        "## Key pages",
        "",
        link("Services", "services", "what support is offered"),
        link("CIPD assignment support", "cipd_assignment_support", "CIPD Level 3, 5 and 7"),
        link("CMI assignment support", "cmi_assignment_support", "CMI Level 2 to 8"),
        link("CIPS assignment support", "cips_assignment_support", "CIPS Level 2 to 6"),
        link("International learners", "international_assignment_support", "support for learners outside the UK"),
        link("Assessment unit guides", "what_we_do", "unit-by-unit guides for each awarding body"),
        link("Course directory", "courses", "active levels and units"),
        link("Find a study centre", "learning_centres", "course providers in the UK and Middle East"),
        link("Quote calculator", "orders:quote", "instant price estimate"),
        link("FAQs", "faq", "quotes, orders, payment, refunds and accounts"),
        link("Learner reviews", "reviews", "published learner feedback"),
        link("Learning Hub", "blog", "articles by course and unit, with every CIPD, CMI and CIPS unit code listed"),
        link("About", "about", "who runs the service and how it works"),
        link("Contact", "contact", "support for questions and existing orders"),
        "",
        *_llms_article_lines(request),
        "## Policies",
        "",
        link("Refund policy", "refund_policy", "how refund requests are reviewed"),
        link("Terms and conditions", "terms_and_conditions", "terms of service"),
        link("Privacy policy", "privacy_policy", "how personal data is handled"),
        "",
        "## Contact",
        "",
        f"- Email: {support_email}",
        "",
        "## Sitemap",
        "",
        f"- [XML sitemap]({_public_absolute_url(request, reverse('sitemap'))}): every public page with the date it last changed",
        "",
    ]
    response = HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "public, max-age=3600"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@rate_limit("public-order", limit=10, window_seconds=3600)
def place_order(request):
    """Keep public entry usable while protecting the authenticated order flow."""
    if request.user.is_authenticated and request.user.role != UserRole.CLIENT:
        messages.info(request, "Place orders with a learner account. Your current account cannot create learner orders.")
        return redirect("dashboard")
    if request.method == "POST":
        selected_provider = request.POST.get("course_type", "").strip().upper()
        selected_level = request.POST.get("course_level", "").strip()
        course_level = None
        if selected_level.isdigit():
            course_level = CourseLevel.objects.filter(
                pk=selected_level,
                is_active=True,
            ).first()
        course_errors = {}
        if selected_provider not in CourseProvider.values:
            course_errors["course_type"] = ["Choose CIPD, CMI, or CIPS as the course provider."]
        if not course_level:
            course_errors["course_level"] = ["Choose an active course level before continuing."]
        elif selected_provider != course_level.provider:
            course_errors["course_type"] = [
                "Choose a course provider that matches the selected course level."
            ]
        if course_errors:
            return _render_place_order_errors(
                request,
                request.POST,
                errors=course_errors,
                non_field_errors=[message for messages_for_field in course_errors.values() for message in messages_for_field],
            )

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
            message = "Choose a suggested unit or enter the unit manually."
            return _render_place_order_errors(
                request,
                request.POST,
                errors={"manual_unit_name": [message]},
                non_field_errors=[message],
            )
        if unit and (manual_unit_code or manual_unit_name):
            message = "Choose a suggested unit or enter a unit manually, not both."
            return _render_place_order_errors(
                request,
                request.POST,
                errors={"manual_unit_name": [message]},
                non_field_errors=[message],
            )
        if not unit and not manual_unit_name:
            message = "Select a suggested unit or enter the unit name manually."
            return _render_place_order_errors(
                request,
                request.POST,
                errors={"manual_unit_name": [message]},
                non_field_errors=[message],
            )

        referencing_style = request.POST.get("referencing_style", "").strip()
        if referencing_style not in Order.ReferencingStyle.values:
            message = "Choose Harvard, APA, MLA, or Others as the referencing style."
            return _render_place_order_errors(
                request,
                request.POST,
                errors={"referencing_style": [message]},
                non_field_errors=[message],
            )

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
        brief_errors = {}
        if not draft["assignment_title"]:
            brief_errors["assignment_title"] = ["Enter an assignment title before continuing."]
        if not draft["assignment_description"]:
            brief_errors["assignment_description"] = ["Enter the assignment description before continuing."]
        if not draft["word_count"]:
            brief_errors["word_count"] = ["Enter the required word count before continuing."]
        if not draft["deadline"]:
            brief_errors["deadline"] = ["Choose the assignment deadline before continuing."]
        if brief_errors:
            non_field_errors = []
            if not draft["assignment_title"] or not draft["word_count"]:
                non_field_errors.append("Add an assignment title and word count before continuing.")
            return _render_place_order_errors(
                request,
                request.POST,
                errors=brief_errors,
                non_field_errors=non_field_errors,
            )
        if not re.fullmatch(r"[1-9]\d{0,10}", draft["word_count"]):
            message = "Enter a positive whole-word count."
            return _render_place_order_errors(
                request,
                request.POST,
                errors={"word_count": [message]},
                non_field_errors=[message],
            )

        uploads = request.FILES.getlist("attachments")
        try:
            _validate_public_order_uploads(uploads)
        except ValidationError as error:
            return _render_place_order_errors(
                request,
                request.POST,
                errors={"attachments": error.messages},
                non_field_errors=error.messages,
            )

        if request.POST.get("terms_accepted") not in {"1", "on", "true", "True"}:
            message = "Accept the Terms & Conditions and Refund Policy before continuing."
            return _render_place_order_errors(
                request,
                request.POST,
                errors={"terms_accepted": [message]},
                non_field_errors=[message],
            )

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
    return render(request, "place_order.html", _place_order_context(_public_order_prefill(request)))


CONTACT_TOPIC_SUBJECT = "Quote question"


def _published_contact_topic(reference):
    """Resolve ``blog-<slug>`` or ``portfolio-<pk>`` to a published item.

    The contact form is only pre-filled from published catalogue content, so a
    crafted link cannot put arbitrary text into a visitor's message.
    """

    from content.models import BlogPost, PortfolioItem, PublicationStatus, RetiredSlug

    kind, _, key = (reference or "").strip().partition("-")
    if not key or len(key) > 300:
        return None
    if kind == "blog":
        queryset, lookup, label = BlogPost.objects, {"slug": key}, "article"
        if not BlogPost.objects.filter(slug=key).exists():
            # A link made before the article's address changed still works.
            retired = RetiredSlug.objects.filter(kind=RetiredSlug.Kind.BLOG, slug=key).first()
            if retired is not None:
                lookup = {"pk": retired.object_id}
    elif kind == "portfolio" and key.isdigit():
        queryset, lookup, label = PortfolioItem.objects, {"pk": int(key)}, "published example"
    else:
        return None
    item = (
        queryset.filter(status=PublicationStatus.PUBLISHED, **lookup)
        .select_related("course_level", "unit")
        .first()
    )
    if item is None:
        return None
    course = " \u00b7 ".join(part for part in (item.course_label(), item.unit_display) if part)
    title = item.public_title()
    message = f"Hello, I read your {label} \u201c{title}\u201d"
    if course:
        message += f" ({course})"
    message += (
        " and I would like help with similar work.\n\n"
        "My deadline is: \nMy word count is: \n"
    )
    return {
        "reference": item.contact_reference(),
        "label": label,
        "title": title,
        "course": course,
        "url": item.get_absolute_url(),
        "order_url": item.similar_work_order_url(),
        "subject": CONTACT_TOPIC_SUBJECT,
        "message": message,
    }


@rate_limit("contact-request", limit=8, window_seconds=3600)
def contact(request):
    form = ContactRequestForm(request.POST or None)
    context = _site_context()
    context["canonical_url"] = _public_absolute_url(request, reverse("contact"))
    context["contact_data"] = request.POST if request.method == "POST" else {}
    source = request.POST if request.method == "POST" else request.GET
    topic = _published_contact_topic(source.get("about", ""))
    context["contact_topic"] = topic
    if topic and request.method != "POST":
        context["contact_data"] = {"subject": topic["subject"], "message": topic["message"]}
    if request.method == "POST" and form.is_valid():
        enquiry = form.save()
        if settings.ADMIN_EMAIL:
            send_mail(
                f"CIPD Help Forum contact: {enquiry.subject}",
                (
                    f"From: {enquiry.name} <{enquiry.email}>\n"
                    f"Phone: {enquiry.phone_number}\n"
                    f"Country: {enquiry.get_country_display()}\n"
                    f"Order: {enquiry.order_number or 'Not supplied'}\n\n"
                    f"{enquiry.message}"
                ),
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
