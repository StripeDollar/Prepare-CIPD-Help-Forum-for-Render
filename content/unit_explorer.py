"""Course unit explorer for the Learning Hub (blog list) page.

The unit and module lists come from ``config.qualification_guides`` so the
Learning Hub, the public unit guide pages and the order form all use one list.
Selecting a unit filters the published articles to that unit.
"""

from collections import Counter
from urllib.parse import urlencode

from django.db.models import Q
from django.urls import reverse

from config.qualification_guides import QUALIFICATION_GUIDES

# Rows shown per level before "Show all"; the rest stay in the page for search
# engines and for visitors without JavaScript.
VISIBLE_ROWS = 6

PROVIDER_PROFILES = {
    "CIPD": {
        "name": "Chartered Institute of Personnel and Development",
        "focus": "People practice",
        "guide_route": "cipd_assessment_units",
        "default_level": 5,
    },
    "CMI": {
        "name": "Chartered Management Institute",
        "focus": "Management and leadership",
        "guide_route": "cmi_assessment_units",
        "default_level": 5,
    },
    "CIPS": {
        "name": "Chartered Institute of Procurement & Supply",
        "focus": "Procurement and supply",
        "guide_route": "cips_assignment_modules",
        "default_level": 4,
    },
}


def _normalise_code(value):
    return "".join((value or "").split()).upper()


def unit_filter_url(provider, code):
    return f"{reverse('blog')}?{urlencode({'provider': provider, 'unit': code})}#articles"


def find_unit(provider, code):
    """Return the guide, level and entry for a provider and unit code, or None."""

    provider = (provider or "").strip().upper()
    code = _normalise_code(code)
    if not provider or not code or len(code) > 32:
        return None
    for guide in QUALIFICATION_GUIDES:
        if guide["provider"] != provider:
            continue
        for level in guide["levels"]:
            for entry in level["entries"]:
                if _normalise_code(entry["code"]) == code:
                    return guide, level, entry
    return None


def _post_unit_keys(post):
    """(provider, code) keys a published post counts towards."""

    if not post.course_level_id:
        return set()
    provider = post.course_level.provider
    codes = set()
    if post.unit_id:
        codes.add(_normalise_code(post.unit.code))
    manual = _normalise_code(post.manual_unit_code)
    if manual:
        codes.add(manual)
        if manual.startswith(provider):
            codes.add(manual[len(provider):])
    return {(provider, code) for code in codes if code}


def article_counts(posts):
    counts = Counter()
    for post in posts:
        for key in _post_unit_keys(post):
            counts[key] += 1
    return counts


def posts_for_unit(posts, provider, code):
    """Filter a BlogPost queryset to one provider and unit code."""

    code = _normalise_code(code)
    return posts.filter(course_level__provider=provider).filter(
        Q(unit__code__iexact=code)
        | Q(manual_unit_code__iexact=code)
        | Q(manual_unit_code__iexact=f"{provider} {code}")
        | Q(manual_unit_code__iexact=f"{provider}{code}")
    )


def build_unit_explorer(*, counts=None, selected=None):
    """Template-ready columns: one per provider, each with its levels and units."""

    counts = counts or Counter()
    selected_provider = selected[0]["provider"] if selected else None
    selected_code = _normalise_code(selected[2]["code"]) if selected else None
    courses = []
    for guide in QUALIFICATION_GUIDES:
        provider = guide["provider"]
        profile = PROVIDER_PROFILES.get(provider, {})
        key = provider.lower()
        item_label = guide.get("item_label", "Unit")
        levels = []
        total = 0
        active_level = None
        for level in guide["levels"]:
            entries = []
            for entry in level["entries"]:
                code_key = _normalise_code(entry["code"])
                is_selected = provider == selected_provider and code_key == selected_code
                if is_selected:
                    active_level = level["level"]
                entries.append(
                    {
                        **entry,
                        "filter_url": unit_filter_url(provider, entry["code"]),
                        "article_count": counts.get((provider, code_key), 0),
                        "is_selected": is_selected,
                        "is_extra": len(entries) >= VISIBLE_ROWS,
                        "search_text": " ".join(
                            (provider, entry["code"], entry["title"], entry.get("type", ""))
                        ).lower(),
                    }
                )
            total += len(entries)
            levels.append(
                {
                    "level": level["level"],
                    "title": level.get("title", ""),
                    "panel_id": f"hub-{key}-level-{level['level']}",
                    "entries": entries,
                    "count": len(entries),
                    "extra_count": max(0, len(entries) - VISIBLE_ROWS),
                }
            )
        level_numbers = [level["level"] for level in levels]
        if active_level is None:
            default = profile.get("default_level")
            active_level = default if default in level_numbers else level_numbers[0]
        guide_url = reverse(profile["guide_route"]) if profile.get("guide_route") else ""
        courses.append(
            {
                "provider": provider,
                "key": key,
                "name": profile.get("name", provider),
                "focus": profile.get("focus", ""),
                "item_label": item_label,
                "item_label_plural": f"{item_label}s",
                "total": total,
                "levels": levels,
                "active_level": active_level,
                "guide_url": guide_url,
                "references": guide.get("references", ()),
            }
        )
    return courses


def selected_unit_context(selected):
    """Heading, order and guide links for the filtered article view."""

    guide, level, entry = selected
    provider = guide["provider"]
    profile = PROVIDER_PROFILES.get(provider, {})
    order_query = urlencode(
        {
            "provider": provider,
            "level": level["level"],
            "unit": entry["code"],
            "unit_name": entry["title"],
        }
    )
    guide_url = ""
    if profile.get("guide_route"):
        guide_url = f"{reverse(profile['guide_route'])}#{provider.lower()}-level-{level['level']}"
    return {
        "provider": provider,
        "code": entry["code"],
        "title": entry["title"],
        "level": level["level"],
        "level_title": level.get("title", ""),
        "item_label": guide.get("item_label", "Unit"),
        "label": f"{provider} {entry['code']} {entry['title']}",
        "order_url": f"{reverse('place_order')}?{order_query}",
        "guide_url": guide_url,
        "clear_url": f"{reverse('blog')}#articles",
    }
