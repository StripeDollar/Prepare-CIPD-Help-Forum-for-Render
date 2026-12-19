"""Content for the public course level pages (/courses/<provider>/level-<n>/).

Each level page lists its own units, grouped as the awarding body groups
them, with a summary, related articles and answers written from the same
data. That makes every level page distinct from its neighbours and from the
all-levels unit guide, which Search Console had flagged as duplicates.
"""

from collections import OrderedDict
from urllib.parse import urlencode

from django.urls import reverse

from config.qualification_guides import QUALIFICATION_GUIDES

from .models import CourseLevel, CourseProvider

SUBJECTS = {
    CourseProvider.CIPD: "people practice",
    CourseProvider.CMI: "management and leadership",
    CourseProvider.CIPS: "procurement and supply",
}
GUIDE_ROUTES = {
    CourseProvider.CIPD: "cipd_assessment_units",
    CourseProvider.CMI: "cmi_assessment_units",
    CourseProvider.CIPS: "cips_assignment_modules",
}
RELATED_ARTICLE_LIMIT = 3


def _guide_level(provider, number):
    for guide in QUALIFICATION_GUIDES:
        if guide["provider"] != provider:
            continue
        for level in guide["levels"]:
            if level["level"] == number:
                return guide, level
    return None, None


def _plural(label, count):
    return label if count == 1 else f"{label}s"


def _soft_lower(name):
    """Lower-case a group name but keep abbreviations such as L&D."""

    return " ".join(word if (word.isupper() or "&" in word) else word.lower() for word in name.split())


def _join(parts):
    parts = [part for part in parts if part]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _code_key(code):
    return "".join((code or "").split()).upper()


def level_units(level):
    """Unit rows for a level page.

    The published unit guide gives the full, grouped list. The course
    catalogue that admins manage still has the last word: a catalogue unit
    with the same code supplies its name, a deactivated one hides the unit,
    and active catalogue units the guide does not list are added at the end.
    """

    guide, guide_level = _guide_level(level.provider, level.level)
    # Query every unit, active or not: a deactivated catalogue unit must hide
    # the guide entry with the same code.
    from .models import CourseUnit

    catalogue = {
        _code_key(unit.code): unit
        for unit in CourseUnit.objects.filter(course_level_id=level.pk).order_by("code")
    }
    rows = []
    listed = set()
    for entry in (guide_level or {}).get("entries", ()):
        key = _code_key(entry["code"])
        listed.add(key)
        unit = catalogue.get(key)
        if unit is not None and not unit.is_active:
            continue
        rows.append(
            {
                "code": unit.code if unit is not None else entry["code"],
                "title": unit.name if unit is not None else entry["title"],
                "type": entry.get("type", ""),
            }
        )
    for key, unit in catalogue.items():
        if key not in listed and unit.is_active:
            rows.append({"code": unit.code, "title": unit.name, "type": "Other units" if guide_level else ""})
    return guide, guide_level, rows


def level_has_units(level):
    return bool(level_units(level)[2])


def _related_posts(level):
    from content.models import BlogPost, PublicationStatus

    return list(
        BlogPost.objects.filter(
            status=PublicationStatus.PUBLISHED,
            course_level__provider=level.provider,
            course_level__level=level.level,
        )
        .select_related("course_level", "unit")
        .order_by("-published_at", "-pk")[:RELATED_ARTICLE_LIMIT]
    )


def _article_counts(provider):
    from content.models import BlogPost, PublicationStatus
    from content.unit_explorer import article_counts

    posts = BlogPost.objects.filter(
        status=PublicationStatus.PUBLISHED, course_level__provider=provider
    ).select_related("course_level", "unit")
    return article_counts(posts)


AWARD_WORDS = ("Award", "Certificate", "Diploma", "Advanced", "Associate", "Foundation", "Professional", "Extended")


def qualification_phrase(title):
    """'the Associate Diploma in ...' or 'Management and Leadership qualifications'."""

    if not title:
        return ""
    if title.startswith(AWARD_WORDS):
        return f"the {title}"
    return f"{title} qualifications"


def level_page_context(level):
    """Everything the course level template needs, built from real unit data."""

    from content.unit_explorer import unit_filter_url

    provider = level.provider
    guide, guide_level, rows = level_units(level)
    item_label = (guide or {}).get("item_label", "Unit")
    item_lower = item_label.lower()
    qualification = (guide_level or {}).get("title") or level.title or ""
    counts = _article_counts(provider)

    groups = OrderedDict()
    for row in rows:
        code_key = "".join(row["code"].split()).upper()
        order_query = urlencode(
            {"provider": provider, "level": level.level, "unit": row["code"], "unit_name": row["title"]}
        )
        row = {
            **row,
            "order_url": f"{reverse('place_order')}?{order_query}",
            "articles_url": unit_filter_url(provider, row["code"]),
            "article_count": counts.get((provider, code_key), 0),
        }
        groups.setdefault(row["type"] or f"{item_label}s", []).append(row)
    group_list = [
        {"name": name, "entries": entries, "count": len(entries), "anchor": f"group-{index}"}
        for index, (name, entries) in enumerate(groups.items(), start=1)
    ]

    total = len(rows)
    label = f"{provider} Level {level.level}"
    code_range = f"{rows[0]['code']}–{rows[-1]['code']}" if total > 1 else (rows[0]["code"] if rows else "")
    group_summary = _join(
        [f"{group['count']} {_soft_lower(group['name'])}" for group in group_list]
    ) if len(group_list) > 1 else ""

    if total:
        summary = f"{label} has {total} {_plural(item_lower, total)}"
        if qualification:
            phrase = qualification_phrase(qualification)
            subject_phrase = f"{label} ({phrase})" if phrase.startswith("the ") else f"{label} {phrase}"
            summary = f"{subject_phrase} list {total} {_plural(item_lower, total)}"
            if phrase.startswith("the "):
                summary = f"{label}, {phrase}, lists {total} {_plural(item_lower, total)}"
        if group_summary:
            summary += f": {group_summary}"
        summary += "."
    else:
        summary = ""

    siblings = [
        {
            "level": other.level,
            "url": other.get_absolute_url(),
            "is_current": other.pk == level.pk,
            "has_units": other.pk == level.pk or level_has_units(other),
        }
        for other in CourseLevel.objects.filter(provider=provider, is_active=True).order_by("level")
    ]
    guide_url = ""
    if guide_level and GUIDE_ROUTES.get(provider):
        guide_url = f"{reverse(GUIDE_ROUTES[provider])}#{provider.lower()}-level-{level.level}"
    references = list((guide or {}).get("references", ()))

    faqs = []
    if total:
        faqs.append(
            {
                "question": f"How many {_plural(item_lower, 2)} are in {label}?",
                "answer": summary + " Your study centre confirms which combination you need.",
            }
        )
        first = group_list[0]
        if len(group_list) > 1:
            faqs.append(
                {
                    "question": f"Which {label} {_plural(item_lower, 2)} are {_soft_lower(first['name'])}?",
                    "answer": _join([f"{row['code']} {row['title']}" for row in first["entries"]]) + ".",
                }
            )
        faqs.append(
            {
                "question": f"Can I get help with a {label} assignment?",
                "answer": (
                    f"Yes. Choose Order Now beside your {item_lower} and the order form opens with {provider}, "
                    f"Level {level.level} and the {item_lower} already filled in. Add your brief, word count and "
                    "deadline, or contact us first if you have a question."
                ),
            }
        )
        if references:
            faqs.append(
                {
                    "question": f"Where can I check the latest {label} {_plural(item_lower, 2)}?",
                    "answer": (
                        f"{provider} updates its specifications from time to time. Check the current "
                        f"specification on the {provider} website, and the brief from your study centre, "
                        f"before you start."
                    ),
                }
            )

    subject = SUBJECTS[provider]
    if total:
        meta_title = f"{label} {item_label}s ({code_range}) and Assignment Help | CIPD Help Forum"
        meta_description = (
            f"All {total} {label} {_plural(item_lower, total)}"
            + (f" for {qualification_phrase(qualification)}" if qualification else "")
            + f", with codes, groups and help with your {subject} assignment."
        )
    else:
        meta_title = f"{label} Assignment Support | CIPD Help Forum"
        meta_description = (
            f"Independent {label} assignment support for {subject}. Share your unit, assessment brief "
            "and deadline to request a clear quote."
        )

    return {
        "level_label": label,
        "qualification_title": qualification,
        "item_label": item_label,
        "item_label_plural": f"{item_label}s",
        "unit_total": total,
        "unit_groups": group_list,
        "unit_rows": [row for group in group_list for row in group["entries"]],
        "code_range": code_range,
        "level_summary": summary,
        "related_posts": _related_posts(level),
        "sibling_levels": siblings,
        "unit_guide_url": guide_url,
        "provider_references": references,
        "level_faqs": faqs,
        "course_level_meta_title": meta_title,
        "course_level_meta_description": meta_description,
        "course_level_intro": (
            f"Every {label} {item_lower} with its code and group, so you can check your brief, "
            f"read related guidance and order help for the right {item_lower}."
            if total
            else f"Prepare a focused {label} support request for {subject}. Include the exact unit, "
            "assessment task, learning outcomes, word count and deadline from your course materials."
        ),
    }
