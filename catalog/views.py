from django.contrib import messages
from django.db.models import Case, Count, IntegerField, Prefetch, Q, When
from django.db.models.deletion import ProtectedError
from django.http import Http404, HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import UserRole
from accounts.permissions import role_required
from audit.services import log_event
from config.seo import THIN_PAGE_NOINDEX_VALUE, public_absolute_url

from .forms import CourseLevelForm, CourseUnitForm
from .models import CourseLevel, CourseProvider, CourseUnit


# These are historical public URL IDs from the original catalogue. Resolve
# them by provider and level because database primary keys are not portable
# across the Render and fresh VPS databases.
LEGACY_COURSE_LEVELS = {
    1: (CourseProvider.CIPD, 3),
    2: (CourseProvider.CIPD, 5),
    3: (CourseProvider.CIPD, 7),
    4: (CourseProvider.CMI, 2),
    5: (CourseProvider.CMI, 3),
    6: (CourseProvider.CMI, 4),
    7: (CourseProvider.CMI, 5),
    8: (CourseProvider.CMI, 6),
    9: (CourseProvider.CMI, 7),
    10: (CourseProvider.CMI, 8),
    11: (CourseProvider.CIPS, 2),
    12: (CourseProvider.CIPS, 3),
    13: (CourseProvider.CIPS, 4),
    14: (CourseProvider.CIPS, 5),
    15: (CourseProvider.CIPS, 6),
}


def _active_course_levels():
    provider_order = Case(
        *[When(provider=provider, then=index) for index, provider in enumerate(CourseProvider.values)],
        output_field=IntegerField(),
    )
    return (
        CourseLevel.objects.filter(is_active=True)
        .annotate(unit_count=Count("units", filter=Q(units__is_active=True)))
        .prefetch_related(Prefetch("units", queryset=CourseUnit.objects.filter(is_active=True).order_by("code")))
        .order_by(provider_order, "level")
    )


def _public_catalogue_context(selected_provider=None):
    all_levels = _active_course_levels()
    counts = dict(CourseLevel.objects.filter(is_active=True).values_list("provider").annotate(count=Count("pk")))
    levels = all_levels.filter(provider=selected_provider) if selected_provider else all_levels
    return {
        "course_levels": levels,
        "course_level_count": sum(counts.values()),
        "provider_filters": [
            {"code": provider, "label": label, "count": counts.get(provider, 0)}
            for provider, label in CourseProvider.choices
        ],
        "selected_provider": selected_provider,
        "selected_provider_label": dict(CourseProvider.choices).get(selected_provider),
    }


def course_list(request):
    context = _public_catalogue_context()
    context["canonical_url"] = public_absolute_url("/courses/")
    return render(request, "catalog/course_list.html", context)


def course_provider(request, provider):
    provider_code = provider.upper()
    provider_label = dict(CourseProvider.choices).get(provider_code)
    if provider_label is None:
        raise Http404("Unknown course provider")
    canonical_path = reverse("catalog:provider", kwargs={"provider": provider_code.lower()})
    if request.path_info != canonical_path:
        return _permanent_redirect_preserving_query(request, canonical_path)
    context = _public_catalogue_context(selected_provider=provider_code)
    context["provider_label"] = provider_label
    context["canonical_url"] = public_absolute_url(canonical_path)
    return render(request, "catalog/course_provider.html", context)


def _permanent_redirect_preserving_query(request, path):
    query = request.META.get("QUERY_STRING", "")
    return HttpResponsePermanentRedirect(f"{path}?{query}" if query else path)


def legacy_course_level_redirect(request, pk):
    target = LEGACY_COURSE_LEVELS.get(pk)
    if target is None:
        raise Http404("Unknown legacy course level")
    provider, number = target
    level = get_object_or_404(
        _active_course_levels(),
        provider=provider,
        level=number,
    )
    return _permanent_redirect_preserving_query(request, level.get_absolute_url())


def course_level_by_slug(request, provider, number):
    provider_code = provider.upper()
    if provider_code not in CourseProvider.values:
        raise Http404("Unknown course provider")
    level = get_object_or_404(
        _active_course_levels(),
        provider=provider_code,
        level=number,
    )
    canonical_path = level.get_absolute_url()
    if request.path_info != canonical_path:
        return _permanent_redirect_preserving_query(request, canonical_path)

    return _render_course_level_detail(request, level)


def _render_course_level_detail(request, level):
    subject = {
        CourseProvider.CIPD: "people practice",
        CourseProvider.CMI: "management and leadership",
        CourseProvider.CIPS: "procurement and supply",
    }[level.provider]
    context = {
        "course_level": level,
        "course_level_meta_title": (
            f"{level.provider} Level {level.level} Assignment Support | CIPD Help Forum"
        ),
        "course_level_meta_description": (
            f"Independent {level.provider} Level {level.level} assignment support for {subject}. "
            "Explore the units, share your assessment brief and deadline, and request a clear quote."
        ),
        "course_level_intro": (
            f"Prepare a focused {level.provider} Level {level.level} support request for "
            f"{subject}. Include the exact unit, assessment task, learning outcomes, word count "
            "and deadline from your current course materials."
        ),
        "provider_support_url": reverse(
            f"{level.provider.lower()}_assignment_support"
        ),
        "canonical_url": public_absolute_url(level.get_absolute_url()),
        "home_canonical_url": public_absolute_url(reverse("home")),
        "courses_canonical_url": public_absolute_url(reverse("courses")),
    }
    response = render(
        request,
        "catalog/course_level_detail.html",
        context,
    )
    # Keep active CMI and CIPS level pages discoverable even before their
    # unit catalogue is populated on a fresh deployment. CIPD level pages
    # without active units remain noindexed until they have substantive data.
    if not level.unit_count and level.provider == CourseProvider.CIPD:
        response["X-Robots-Tag"] = THIN_PAGE_NOINDEX_VALUE
    return response


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def admin_levels(request):
    form = CourseLevelForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        level = form.save()
        log_event(request, "course_level.created", level)
        messages.success(request, "Course level created.")
        return redirect("catalog:admin_levels")
    levels = CourseLevel.objects.annotate(unit_count=Count("units")).order_by("provider", "level")
    return render(request, "catalog/admin_levels.html", {"levels": levels, "form": form})


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def admin_level_edit(request, pk):
    level = get_object_or_404(CourseLevel, pk=pk)
    form = CourseLevelForm(request.POST or None, instance=level)
    if request.method == "POST" and form.is_valid():
        level = form.save()
        log_event(request, "course_level.updated", level)
        messages.success(request, "Course level updated.")
        return redirect("catalog:admin_levels")
    return render(request, "catalog/admin_level_form.html", {"form": form, "course_level": level})


@role_required(UserRole.ADMIN)
@require_POST
def admin_level_toggle_active(request, pk):
    level = get_object_or_404(CourseLevel, pk=pk)
    level.is_active = not level.is_active
    level.save(update_fields=["is_active", "updated_at"])
    log_event(request, "course_level.activated" if level.is_active else "course_level.deactivated", level)
    messages.success(request, "Course level visibility updated.")
    return redirect("catalog:admin_levels")


@role_required(UserRole.ADMIN)
@require_POST
def admin_level_delete(request, pk):
    level = get_object_or_404(CourseLevel, pk=pk)
    label = level.display_name
    try:
        level.delete()
    except ProtectedError:
        messages.error(request, "This course level has related units, orders, or content. Deactivate it instead of deleting it.")
    else:
        log_event(request, "course_level.deleted", None, {"course_level": label})
        messages.success(request, "Course level deleted.")
    return redirect("catalog:admin_levels")


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def admin_units(request):
    form = CourseUnitForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        unit = form.save()
        log_event(request, "course_unit.created", unit)
        messages.success(request, "Course unit created.")
        return redirect("catalog:admin_units")
    units = CourseUnit.objects.select_related("course_level").order_by("course_level__provider", "course_level__level", "code")
    return render(request, "catalog/admin_units.html", {"units": units, "form": form})


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def admin_unit_edit(request, pk):
    unit = get_object_or_404(CourseUnit, pk=pk)
    form = CourseUnitForm(request.POST or None, instance=unit)
    if request.method == "POST" and form.is_valid():
        unit = form.save()
        log_event(request, "course_unit.updated", unit)
        messages.success(request, "Course unit updated.")
        return redirect("catalog:admin_units")
    return render(request, "catalog/admin_unit_form.html", {"form": form, "course_unit": unit})


@role_required(UserRole.ADMIN)
@require_POST
def admin_unit_toggle_active(request, pk):
    unit = get_object_or_404(CourseUnit, pk=pk)
    unit.is_active = not unit.is_active
    unit.save(update_fields=["is_active", "updated_at"])
    log_event(request, "course_unit.activated" if unit.is_active else "course_unit.deactivated", unit)
    messages.success(request, "Course unit visibility updated.")
    return redirect("catalog:admin_units")


@role_required(UserRole.ADMIN)
@require_POST
def admin_unit_delete(request, pk):
    unit = get_object_or_404(CourseUnit, pk=pk)
    label = f"{unit.code} - {unit.name}"
    try:
        unit.delete()
    except ProtectedError:
        messages.error(request, "This unit has related orders or content. Deactivate it instead of deleting it.")
    else:
        log_event(request, "course_unit.deleted", None, {"unit": label})
        messages.success(request, "Course unit deleted.")
    return redirect("catalog:admin_units")
