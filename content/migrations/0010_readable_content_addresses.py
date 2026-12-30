"""Numbered, readable, permanent web addresses for blog articles and portfolio examples.

Published pieces are numbered in the order they went live: the first article
is 1, the next 2, and so on (portfolio examples have their own sequence). The
number starts the address, followed by words from the provider, unit code and
title, so the same unit posted several times always gets its own address:

    /blog/1-cipd-5co01-how-to-plan-your-assignment/
    /blog/2-cipd-5co01-how-to-plan-your-assignment/

Every blog address in use before this change is kept as a permanent redirect
to its new numbered address; old numeric portfolio addresses redirect in the
view. Drafts are numbered when they are first published.
"""

import re

from django.db import migrations, models
from django.utils.text import slugify

PORTFOLIO_SLUG_MAX = 90
BLOG_SLUG_MAX = 280
WORDS_MAX = 90


def _base(provider, code, title, fallback):
    title_slug = slugify(title or "")
    padded = f"-{title_slug}-"
    prefix = []
    provider_slug, code_slug = slugify(provider or ""), slugify(code or "")
    if provider_slug and code_slug.startswith(f"{provider_slug}-"):
        provider_slug = ""  # "CMI 501" already names the provider.
    for token_slug in (provider_slug, code_slug):
        if token_slug and f"-{token_slug}-" not in padded and token_slug not in prefix:
            prefix.append(token_slug)
    base = "-".join(part for part in (*prefix, title_slug) if part) or fallback
    if len(base) > WORDS_MAX:
        base = base[:WORDS_MAX].rsplit("-", 1)[0] or base[:WORDS_MAX]
    return base.strip("-") or fallback


def _numbered(number, words, max_length):
    prefix = f"{number}-"
    words = (words or "").strip("-")
    room = max_length - len(prefix)
    if len(words) > room:
        words = words[:room].rsplit("-", 1)[0] or words[:room]
    return f"{prefix}{words.strip('-')}" if words else str(number)


def _unit_bits(item):
    code = item.unit.code if item.unit_id else (item.manual_unit_code or "").strip()
    provider = item.course_level.provider if item.course_level_id else ""
    return provider, code


def number_portfolio(apps, schema_editor):
    PortfolioItem = apps.get_model("content", "PortfolioItem")
    items = PortfolioItem.objects.select_related("course_level", "unit")
    used = set()
    number = 0
    for item in items.filter(status="published").order_by("published_at", "created_at", "pk"):
        number += 1
        provider, code = _unit_bits(item)
        slug = _numbered(number, _base(provider, code, item.assignment_title, "example"), PORTFOLIO_SLUG_MAX)
        used.add(slug)
        PortfolioItem.objects.filter(pk=item.pk).update(slug=slug, public_number=number)
    for item in items.exclude(status="published").order_by("created_at", "pk"):
        provider, code = _unit_bits(item)
        base = _base(provider, code, item.assignment_title, "example")
        candidate, counter = base, 2
        while candidate in used:
            candidate = f"{base}-{counter}"
            counter += 1
        used.add(candidate)
        PortfolioItem.objects.filter(pk=item.pk).update(slug=candidate)


def number_blog_posts(apps, schema_editor):
    BlogPost = apps.get_model("content", "BlogPost")
    RetiredSlug = apps.get_model("content", "RetiredSlug")
    number = 0
    for post in BlogPost.objects.filter(status="published").order_by("published_at", "created_at", "pk"):
        number += 1
        old_slug = post.slug
        # Keep the words the administrator chose; only the number is added.
        words = re.sub(r"^\d+-", "", old_slug) if re.match(r"^\d+-", old_slug or "") else old_slug
        new_slug = _numbered(number, words, BLOG_SLUG_MAX)
        BlogPost.objects.filter(pk=post.pk).update(slug=new_slug, public_number=number)
        if old_slug and old_slug != new_slug:
            RetiredSlug.objects.update_or_create(kind="blog", slug=old_slug, defaults={"object_id": post.pk})


class Migration(migrations.Migration):

    dependencies = [
        ("content", "0009_reviews_publish_without_approval"),
    ]

    operations = [
        migrations.CreateModel(
            name="RetiredSlug",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("blog", "Blog post"), ("portfolio", "Portfolio example")], max_length=12)),
                ("slug", models.SlugField(max_length=280)),
                ("object_id", models.PositiveBigIntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("kind", "slug"), name="unique_retired_content_slug")],
            },
        ),
        migrations.AddField(
            model_name="portfolioitem",
            name="slug",
            field=models.SlugField(blank=True, max_length=PORTFOLIO_SLUG_MAX, null=True),
        ),
        migrations.AddField(
            model_name="portfolioitem",
            name="public_number",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True, unique=True),
        ),
        migrations.AddField(
            model_name="blogpost",
            name="public_number",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True, unique=True),
        ),
        migrations.RunPython(number_portfolio, migrations.RunPython.noop),
        migrations.RunPython(number_blog_posts, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="portfolioitem",
            name="slug",
            field=models.SlugField(blank=True, max_length=PORTFOLIO_SLUG_MAX, unique=True),
        ),
    ]
