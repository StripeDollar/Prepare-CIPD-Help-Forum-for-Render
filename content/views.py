from mimetypes import guess_type

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import strip_tags
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import UserRole
from accounts.permissions import role_required
from audit.services import log_event
from communications.services import notify_client_review_submitted, notify_writer_feedback_submitted
from config.seo import THIN_PAGE_NOINDEX_VALUE, public_absolute_url
from orders.models import Order

from .document_previews import DocumentPreviewError, preview_page_count, preview_page_image
from .forms import (
    AdminReviewForm,
    AdminWriterFeedbackForm,
    BlogPostForm,
    FAQForm,
    PortfolioItemForm,
    ReviewForm,
    SiteSettingsForm,
    WriterFeedbackForm,
)
from .models import BlogPost, FAQ, PortfolioItem, PublicationStatus, RetiredSlug, Review, SiteSettings, WriterFeedback
from .public_context import approved_review_context
from .unit_explorer import (
    article_counts,
    build_unit_explorer,
    find_unit,
    posts_for_unit,
    selected_unit_context,
)


def _administrator_request(request) -> bool:
    return request.user.is_authenticated and request.user.is_administrator


def _preview_pages(document, route_name: str, **route_kwargs) -> tuple[list[dict[str, object]], bool]:
    """Build controlled image-preview URLs without exposing a source-file URL."""

    if not document:
        return [], False
    try:
        count = preview_page_count(document)
    except DocumentPreviewError:
        return [], True
    return [
        {
            "number": page_number,
            "url": reverse(route_name, kwargs={**route_kwargs, "page": page_number}),
        }
        for page_number in range(1, count + 1)
    ], False


def _preview_image_response(document, page_number: int, *, public: bool) -> HttpResponse:
    try:
        rendered_page = preview_page_image(document, page_number)
    except DocumentPreviewError as error:
        raise Http404("This document preview is unavailable.") from error

    response = HttpResponse(rendered_page, content_type="image/webp")
    response["Content-Disposition"] = f'inline; filename="published-preview-page-{page_number}.webp"'
    if public:
        response["Cache-Control"] = (
            f"public, max-age={settings.PUBLIC_DOCUMENT_PREVIEW_CACHE_SECONDS}"
        )
    else:
        response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Robots-Tag"] = "noindex, noarchive"
    return response


def _preview_ready_for_publication(request, document) -> bool:
    if not document:
        return True
    try:
        preview_page_count(document)
    except DocumentPreviewError:
        messages.error(
            request,
            "This item cannot be published until its document can be rendered as image pages.",
        )
        return False
    return True


def portfolio_list(request):
    items = PortfolioItem.objects.filter(status=PublicationStatus.PUBLISHED).select_related("course_level", "unit")
    has_public_items = items.exists()
    response = render(
        request,
        "content/portfolio_list.html",
        {
            "portfolio_items": items,
            "canonical_url": public_absolute_url("/portfolio/"),
        },
    )
    if not has_public_items:
        response["X-Robots-Tag"] = THIN_PAGE_NOINDEX_VALUE
    return response


def _visible_to(request, queryset):
    if not request.user.is_authenticated or not request.user.is_administrator:
        return queryset.filter(status=PublicationStatus.PUBLISHED)
    return queryset


def _redirect_retired_slug(request, model, kind, slug):
    """Send an old web address to the page it now lives at, or 404."""

    retired = RetiredSlug.objects.filter(kind=kind, slug=slug).first()
    if retired is not None:
        item = _visible_to(request, model.objects.all()).filter(pk=retired.object_id).first()
        if item is not None:
            return redirect(item.get_absolute_url(), permanent=True)
    raise Http404("This page is unavailable.")


def _same_unit_context(item):
    """Ordered links to every other published piece on the same unit.

    Each repeat of a unit links to the others, so crawlers reach all of them
    from any one, and readers see them in the order they were posted.
    """

    articles = list(item.published_on_same_unit(BlogPost).select_related("author"))
    examples = list(item.published_on_same_unit(PortfolioItem))
    return {
        "unit_sequence": item.unit_sequence(),
        "same_unit_articles": [post for post in articles if not (isinstance(item, BlogPost) and post.pk == item.pk)],
        "same_unit_examples": [example for example in examples if not (isinstance(item, PortfolioItem) and example.pk == item.pk)],
    }


def portfolio_detail_by_id(request, pk):
    """Old numeric portfolio addresses move permanently to the readable one."""

    item = get_object_or_404(_visible_to(request, PortfolioItem.objects.all()), pk=pk)
    return redirect(item.get_absolute_url(), permanent=True)


def portfolio_detail(request, slug):
    items = _visible_to(request, PortfolioItem.objects.select_related("course_level", "unit"))
    item = items.filter(slug=slug).first()
    if item is None:
        return _redirect_retired_slug(request, PortfolioItem, RetiredSlug.Kind.PORTFOLIO, slug)
    preview_pages, preview_error = _preview_pages(
        item.document,
        "portfolio_preview_image",
        pk=item.pk,
    )
    return render(
        request,
        "content/portfolio_detail.html",
        {
            "portfolio_item": item,
            "portfolio_preview_pages": preview_pages,
            "portfolio_preview_error": preview_error,
            "canonical_url": public_absolute_url(item.get_absolute_url()),
            "home_canonical_url": public_absolute_url(reverse("home")),
            "portfolio_list_url": public_absolute_url(reverse("portfolio")),
            **_same_unit_context(item),
        },
    )


@xframe_options_sameorigin
def portfolio_document(request, pk):
    """Administrator-only source-file access; never linked from public pages."""

    if not _administrator_request(request):
        raise Http404("This source document is unavailable.")
    item = get_object_or_404(PortfolioItem, pk=pk)
    if not item.document:
        raise Http404("This portfolio preview is unavailable.")

    try:
        document = item.document.open("rb")
    except (FileNotFoundError, OSError, ValueError) as error:
        raise Http404("This portfolio preview is unavailable.") from error

    response = FileResponse(document, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="portfolio-preview.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Robots-Tag"] = "noindex, noarchive"
    # Browsers cannot completely prevent downloading or copying an inline PDF;
    # public pages instead receive rasterised preview images.
    return response


def portfolio_preview_image(request, pk, page):
    items = PortfolioItem.objects.all()
    if not _administrator_request(request):
        items = items.filter(status=PublicationStatus.PUBLISHED)
    item = get_object_or_404(items, pk=pk)
    return _preview_image_response(
        item.document,
        page,
        public=item.status == PublicationStatus.PUBLISHED,
    )


def blog_list(request):
    published = BlogPost.objects.filter(status=PublicationStatus.PUBLISHED).select_related(
        "course_level", "unit", "author"
    )
    selected = find_unit(request.GET.get("provider"), request.GET.get("unit"))
    unit_filter = selected_unit_context(selected) if selected else None
    if selected:
        posts = posts_for_unit(published, selected[0]["provider"], selected[2]["code"])
        featured_post = None
    else:
        posts = published
        featured_post = posts.first()
        if featured_post:
            posts = posts.exclude(pk=featured_post.pk)
    has_public_posts = published.exists()
    response = render(
        request,
        "content/blog_list.html",
        {
            "featured_post": featured_post,
            "posts": posts,
            "unit_filter": unit_filter,
            "unit_explorer": build_unit_explorer(counts=article_counts(published), selected=selected),
            "canonical_url": public_absolute_url("/blog/"),
        },
    )
    if selected:
        # Filtered views are for visitors; search engines index the full hub.
        response["X-Robots-Tag"] = "noindex, follow"
    elif not has_public_posts:
        response["X-Robots-Tag"] = THIN_PAGE_NOINDEX_VALUE
    return response


def _reading_minutes(text, words_per_minute=200):
    """Whole minutes to read plain article text; at least one when there is any."""

    words = len(strip_tags(text or "").split())
    if not words:
        return 0
    return max(1, round(words / words_per_minute))


def blog_detail(request, slug):
    posts = _visible_to(request, BlogPost.objects.select_related("course_level", "unit", "author"))
    post = posts.filter(slug=slug).first()
    if post is None:
        return _redirect_retired_slug(request, BlogPost, RetiredSlug.Kind.BLOG, slug)
    preview_pages, preview_error = _preview_pages(
        post.document,
        "blog_preview_image",
        slug=post.slug,
    )
    article_image_url = ""
    if post.featured_image:
        article_image_url = public_absolute_url(
            reverse("blog_featured_image", kwargs={"slug": post.slug})
        )
    return render(
        request,
        "content/blog_detail.html",
        {
            "post": post,
            "blog_preview_pages": preview_pages,
            "blog_preview_error": preview_error,
            "article_image_url": article_image_url,
            "reading_minutes": _reading_minutes(post.body),
            "home_canonical_url": public_absolute_url(reverse("home")),
            "canonical_url": public_absolute_url(f"/blog/{post.slug}/"),
            "blog_list_url": public_absolute_url(reverse("blog")),
            **_same_unit_context(post),
        },
    )


def blog_featured_image(request, slug):
    """Serve only published blog artwork without exposing the media directory."""

    post = get_object_or_404(
        BlogPost.objects.filter(status=PublicationStatus.PUBLISHED),
        slug=slug,
    )
    if not post.featured_image:
        raise Http404("This article has no featured image.")
    content_type = guess_type(post.featured_image.name)[0] or "application/octet-stream"
    response = FileResponse(post.featured_image.open("rb"), content_type=content_type)
    response["Cache-Control"] = "public, max-age=3600"
    return response


def blog_preview_image(request, slug, page):
    posts = BlogPost.objects.all()
    if not _administrator_request(request):
        posts = posts.filter(status=PublicationStatus.PUBLISHED)
    post = get_object_or_404(posts, slug=slug)
    return _preview_image_response(
        post.document,
        page,
        public=post.status == PublicationStatus.PUBLISHED,
    )


def review_list(request):
    context = approved_review_context()
    context["canonical_url"] = public_absolute_url("/reviews/")
    response = render(request, "content/review_list.html", context)
    if not context["review_count"]:
        response["X-Robots-Tag"] = THIN_PAGE_NOINDEX_VALUE
    return response


REVIEW_LOCKED_MESSAGE = "Reviews cannot be changed after they are submitted."


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def submit_review(request, order_number):
    """A learner rates a completed order once. The review publishes at once.

    After submission the learner can read the review but never change it,
    including when they later ask for a revision. Administrators can still
    edit or remove it from Review management.
    """

    order = get_object_or_404(Order.objects.select_related("assigned_writer"), order_number=order_number, client=request.user)
    review = Review.objects.filter(order=order).first()
    if review is not None:
        if request.method == "POST":
            messages.info(request, REVIEW_LOCKED_MESSAGE)
            return redirect("content:submit_review", order_number=order.order_number)
        feedback = WriterFeedback.objects.filter(order=order).first()
        return render(request, "content/review_detail.html", {"order": order, "review": review, "writer_feedback": feedback})
    if order.status != Order.Status.COMPLETED:
        raise Http404("Reviews open once the order is completed.")
    form = ReviewForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        review = form.save(commit=False)
        review.client = request.user
        review.order = order
        review.writer = order.assigned_writer
        review.country = request.user.country
        review.status = Review.Status.APPROVED
        try:
            with transaction.atomic():
                review.full_clean()
                review.save()
        except IntegrityError:
            # A second tab or double click lost the race; the first review stands.
            messages.info(request, REVIEW_LOCKED_MESSAGE)
            return redirect("content:submit_review", order_number=order.order_number)
        except ValidationError as error:
            if "country" in getattr(error, "message_dict", {}):
                form.add_error(None, "Add your country in Profile settings before publishing a review.")
            else:
                form.add_error(None, " ".join(error.messages))
            return render(request, "content/review_form.html", {"form": form, "order": order})
        log_event(request, "review.submitted", review, {"order_number": order.order_number, "rating": review.rating})
        notify_client_review_submitted(review)
        messages.success(request, "Thank you. Your review is now published.")
        return redirect("orders:detail", order_number=order.order_number)
    return render(request, "content/review_form.html", {"form": form, "order": order})


@role_required(UserRole.WRITER)
@require_http_methods(["GET", "POST"])
def writer_feedback(request, order_number):
    """The writer rates the learner, only after the learner reviewed the order.

    One rating per order, never editable by the writer once submitted.
    """

    order = get_object_or_404(Order.objects.select_related("client"), order_number=order_number)
    review = Review.objects.filter(order=order).first()
    writer_id = (review.writer_id if review and review.writer_id else order.assigned_writer_id)
    if writer_id != request.user.pk:
        raise Http404("Only the writer who delivered this order can rate the learner.")
    feedback = WriterFeedback.objects.filter(order=order).first()
    if feedback is not None:
        if request.method == "POST":
            messages.info(request, REVIEW_LOCKED_MESSAGE)
            return redirect("content:writer_feedback", order_number=order.order_number)
        return render(request, "content/writer_feedback_detail.html", {"order": order, "review": review, "feedback": feedback})
    if review is None:
        messages.info(request, "You can rate the learner after they have reviewed this order.")
        return redirect("orders:detail", order_number=order.order_number)
    form = WriterFeedbackForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        feedback = form.save(commit=False)
        feedback.order = order
        feedback.writer = request.user
        feedback.client = order.client
        try:
            with transaction.atomic():
                feedback.full_clean()
                feedback.save()
        except IntegrityError:
            messages.info(request, REVIEW_LOCKED_MESSAGE)
            return redirect("content:writer_feedback", order_number=order.order_number)
        except ValidationError as error:
            form.add_error(None, " ".join(error.messages))
            return render(request, "content/writer_feedback_form.html", {"form": form, "order": order, "review": review})
        log_event(request, "writer_feedback.submitted", feedback, {"order_number": order.order_number, "rating": feedback.rating})
        notify_writer_feedback_submitted(feedback)
        messages.success(request, "Thank you. Your feedback for the learner has been saved.")
        return redirect("orders:detail", order_number=order.order_number)
    return render(request, "content/writer_feedback_form.html", {"form": form, "order": order, "review": review})


def default_faqs():
    """Answers shown, and marked up as FAQPage, until admins publish their own FAQs.

    Prices come from the live pricing configuration so the answer never drifts
    from what the quote calculator and checkout charge.
    """

    from orders.models import PricingConfiguration

    pricing = PricingConfiguration.current()
    return [
        {
            "question": "Which courses do you support?",
            "answer": (
                "We support requests for CIPD Level 3, 5 and 7; CMI Level 2 to 8; and CIPS Level 2 to 6. "
                "Include your exact unit code and title when you request a quote or place an order."
            ),
        },
        {
            "question": "How is the price calculated?",
            "answer": (
                f"One page is {pricing.words_per_page} words. The rate is \u00a3{pricing.gbp_price_per_page} per page in GBP, "
                f"\u20ac{pricing.eur_price_per_page} in EUR and ${pricing.usd_price_per_page} in USD. Partial pages are "
                "rounded to one decimal place, and the price is fixed on the order when you place it."
            ),
        },
        {
            "question": "Can I get a quote before opening an account?",
            "answer": (
                "Yes. Use the quote calculator or the quote request form to share your assignment details. "
                "You create or log in to an account when you are ready to place the order."
            ),
        },
        {
            "question": "How does the order process work?",
            "answer": (
                "Place the order with your brief and files, then pay securely. Once payment is confirmed a subject "
                "writer takes on the order, and the work is checked by our team before it is delivered to your order "
                "page. You can follow progress and send messages from your dashboard, and ask for a revision if the "
                "work does not meet the brief."
            ),
        },
        {
            "question": "How do I pay, and is payment secure?",
            "answer": (
                "You pay on a secure hosted checkout page provided by Stripe or Paystack. Card details are entered "
                "with the payment provider and never reach CIPD Help Forum. Your order is confirmed only after the "
                "provider verifies the payment, and a receipt is then available in your dashboard."
            ),
        },
        {
            "question": "What happens if I close the checkout before paying?",
            "answer": (
                "No payment is taken. Your order stays saved, and you can return to it to continue the same "
                "checkout, choose another payment method or cancel the checkout."
            ),
        },
        {
            "question": "Can I pay another way, such as a bank transfer?",
            "answer": (
                "Yes, if our support team has given you payment details. Place your order first, pay using those "
                "details, then open the order and choose \"Paid another way?\". Enter the amount, date, the name on "
                "the paying account and the transaction reference, and upload the receipt. We confirm the order once "
                "we find the payment in our account, usually within one working day."
            ),
        },
        {
            "question": "Can I get a refund?",
            "answer": (
                "Contact support with your order number and payment reference. Requests are reviewed against the "
                "order status and the work already completed, and approved refunds go back to the original payment "
                "method. The refund policy explains the details."
            ),
        },
        {
            "question": "Are you affiliated with CIPD, CMI or CIPS?",
            "answer": (
                "No. CIPD Help Forum is an independent writing support service and is not affiliated with, "
                "approved by or endorsed by CIPD, CMI or CIPS."
            ),
        },
    ]


def faq_list(request):
    published = list(FAQ.objects.filter(is_published=True))
    return render(
        request,
        "content/faq_list.html",
        {
            "faqs": published or default_faqs(),
            "site_settings": SiteSettings.current(),
            "canonical_url": public_absolute_url("/faq/"),
        },
    )


def legacy_portfolio_list(request):
    """Redirect duplicate public portfolio URLs to their canonical route."""

    return redirect("portfolio", permanent=True)


def legacy_portfolio_detail(request, pk):
    """Redirect duplicate public portfolio URLs straight to the readable address."""

    return portfolio_detail_by_id(request, pk)


def legacy_blog_list(request):
    """Redirect duplicate public blog URLs to their canonical route."""

    return redirect("blog", permanent=True)


def legacy_blog_detail(request, slug):
    """Redirect duplicate public blog URLs to the article's current address in one step."""

    posts = _visible_to(request, BlogPost.objects.all())
    post = posts.filter(slug=slug).first()
    if post is None:
        retired = RetiredSlug.objects.filter(kind=RetiredSlug.Kind.BLOG, slug=slug).first()
        post = posts.filter(pk=retired.object_id).first() if retired else None
    if post is not None:
        return redirect(post.get_absolute_url(), permanent=True)
    return redirect("blog_detail", slug=slug, permanent=True)


def legacy_review_list(request):
    """Redirect the legacy review list to its canonical public URL."""

    return redirect("reviews", permanent=True)


def legacy_faq_list(request):
    """Redirect the legacy FAQ list to its canonical public URL."""

    return redirect("faq", permanent=True)


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def portfolio_create(request):
    form = PortfolioItemForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.created_by = request.user
        item.full_clean()
        item.save()
        log_event(request, "portfolio.created", item)
        return redirect(item.get_absolute_url())
    return render(request, "content/portfolio_form.html", {"form": form, "is_edit": False})


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def blog_create(request):
    form = BlogPostForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        post = form.save(commit=False)
        post.author = request.user
        post.full_clean()
        post.save()
        log_event(request, "blog.created", post)
        return redirect("blog_detail", slug=post.slug)
    return render(request, "content/blog_form.html", {"form": form, "is_edit": False})


@role_required(UserRole.ADMIN)
def admin_portfolio_list(request):
    items = PortfolioItem.objects.select_related("course_level", "unit", "created_by")
    status = request.GET.get("status")
    if status in PublicationStatus.values:
        items = items.filter(status=status)
    return render(
        request,
        "content/admin_portfolio_list.html",
        {"portfolio_items": items, "selected_status": status, "publication_statuses": PublicationStatus.choices},
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def portfolio_edit(request, pk):
    item = get_object_or_404(PortfolioItem, pk=pk)
    form = PortfolioItemForm(request.POST or None, request.FILES or None, instance=item)
    if request.method == "POST" and form.is_valid():
        item = form.save()
        log_event(request, "portfolio.updated", item)
        messages.success(request, "Portfolio item updated.")
        return redirect("content:admin_portfolio_list")
    return render(request, "content/portfolio_form.html", {"form": form, "portfolio_item": item, "is_edit": True})


@role_required(UserRole.ADMIN)
@require_POST
def portfolio_publish(request, pk):
    item = get_object_or_404(PortfolioItem, pk=pk)
    if item.status != PublicationStatus.PUBLISHED:
        if not _preview_ready_for_publication(request, item.document):
            return redirect("content:admin_portfolio_list")
        item.status = PublicationStatus.PUBLISHED
        item.save(update_fields=["status", "published_at", "updated_at"])
        log_event(request, "portfolio.published", item)
        messages.success(request, "Portfolio item published.")
    return redirect("content:admin_portfolio_list")


@role_required(UserRole.ADMIN)
@require_POST
def portfolio_delete(request, pk):
    item = get_object_or_404(PortfolioItem, pk=pk)
    label = item.assignment_title
    item.delete()
    log_event(request, "portfolio.deleted", None, {"assignment_title": label})
    messages.success(request, "Portfolio item deleted.")
    return redirect("content:admin_portfolio_list")


@role_required(UserRole.ADMIN)
def admin_blog_list(request):
    posts = BlogPost.objects.select_related("course_level", "unit", "author")
    status = request.GET.get("status")
    if status in PublicationStatus.values:
        posts = posts.filter(status=status)
    return render(
        request,
        "content/admin_blog_list.html",
        {"posts": posts, "selected_status": status, "publication_statuses": PublicationStatus.choices},
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def blog_edit(request, slug):
    post = get_object_or_404(BlogPost, slug=slug)
    form = BlogPostForm(request.POST or None, request.FILES or None, instance=post)
    if request.method == "POST" and form.is_valid():
        post = form.save()
        log_event(request, "blog.updated", post)
        messages.success(request, "Blog post updated.")
        return redirect("content:admin_blog_list")
    return render(request, "content/blog_form.html", {"form": form, "post": post, "is_edit": True})


@role_required(UserRole.ADMIN)
@require_POST
def blog_publish(request, slug):
    post = get_object_or_404(BlogPost, slug=slug)
    if post.status != PublicationStatus.PUBLISHED:
        if not _preview_ready_for_publication(request, post.document):
            return redirect("content:admin_blog_list")
        post.status = PublicationStatus.PUBLISHED
        post.save(update_fields=["status", "published_at", "updated_at"])
        log_event(request, "blog.published", post)
        messages.success(request, "Blog post published.")
    return redirect("content:admin_blog_list")


@role_required(UserRole.ADMIN)
@require_POST
def blog_delete(request, slug):
    post = get_object_or_404(BlogPost, slug=slug)
    title = post.title
    post.delete()
    log_event(request, "blog.deleted", None, {"title": title})
    messages.success(request, "Blog post deleted.")
    return redirect("content:admin_blog_list")


@role_required(UserRole.ADMIN)
def admin_reviews(request):
    view = "writer" if request.GET.get("view") == "writer" else "client"
    reviews = Review.objects.select_related("client", "order", "writer")
    status = request.GET.get("status")
    if status in Review.Status.values:
        reviews = reviews.filter(status=status)
    return render(
        request,
        "content/admin_reviews.html",
        {
            "reviews": reviews,
            "selected_status": status,
            "review_statuses": Review.Status.choices,
            "view": view,
            "writer_feedback_list": WriterFeedback.objects.select_related("order", "writer", "client") if view == "writer" else [],
            "writer_feedback_count": WriterFeedback.objects.count(),
            "client_review_count": Review.objects.count(),
        },
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def review_edit(request, pk):
    review = get_object_or_404(Review, pk=pk)
    form = AdminReviewForm(request.POST or None, instance=review)
    if request.method == "POST" and form.is_valid():
        review = form.save()
        log_event(request, "review.updated", review)
        messages.success(request, "Review updated.")
        return redirect("content:admin_reviews")
    return render(request, "content/admin_review_form.html", {"form": form, "review": review})


@role_required(UserRole.ADMIN)
@require_POST
def review_approve(request, pk):
    review = get_object_or_404(Review, pk=pk)
    if review.status != Review.Status.APPROVED:
        review.status = Review.Status.APPROVED
        review.save(update_fields=["status", "updated_at"])
        log_event(request, "review.published", review)
        messages.success(request, "The review is shown on the website again.")
    return redirect("content:admin_reviews")


@role_required(UserRole.ADMIN)
@require_POST
def review_feature(request, pk):
    review = get_object_or_404(Review, pk=pk)
    if review.status != Review.Status.APPROVED:
        messages.error(request, "Publish the review before featuring it.")
    else:
        review.featured = not review.featured
        review.save(update_fields=["featured", "updated_at"])
        log_event(request, "review.featured" if review.featured else "review.unfeatured", review)
        messages.success(request, "Review feature status updated.")
    return redirect("content:admin_reviews")


@role_required(UserRole.ADMIN)
@require_POST
def review_delete(request, pk):
    review = get_object_or_404(Review, pk=pk)
    label = review.display_name
    order_number = review.order.order_number if review.order else ""
    review.delete()
    log_event(request, "review.deleted", None, {"reviewer": label, "order_number": order_number})
    messages.success(request, "Review removed from the website. The order is unchanged.")
    return redirect("content:admin_reviews")


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def writer_feedback_edit(request, pk):
    feedback = get_object_or_404(WriterFeedback.objects.select_related("order", "writer", "client"), pk=pk)
    form = AdminWriterFeedbackForm(request.POST or None, instance=feedback)
    if request.method == "POST" and form.is_valid():
        feedback = form.save()
        log_event(request, "writer_feedback.updated", feedback)
        messages.success(request, "Writer feedback updated.")
        return redirect(reverse("content:admin_reviews") + "?view=writer")
    return render(request, "content/admin_writer_feedback_form.html", {"form": form, "feedback": feedback})


@role_required(UserRole.ADMIN)
@require_POST
def writer_feedback_delete(request, pk):
    feedback = get_object_or_404(WriterFeedback, pk=pk)
    order_number = feedback.order.order_number if feedback.order else ""
    feedback.delete()
    log_event(request, "writer_feedback.deleted", None, {"order_number": order_number})
    messages.success(request, "Writer feedback removed. The order is unchanged.")
    return redirect(reverse("content:admin_reviews") + "?view=writer")


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def admin_faqs(request):
    form = FAQForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        faq = form.save()
        log_event(request, "faq.created", faq)
        messages.success(request, "FAQ created.")
        return redirect("content:admin_faqs")
    return render(request, "content/admin_faqs.html", {"faqs": FAQ.objects.all(), "form": form})


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def faq_edit(request, pk):
    faq = get_object_or_404(FAQ, pk=pk)
    form = FAQForm(request.POST or None, instance=faq)
    if request.method == "POST" and form.is_valid():
        faq = form.save()
        log_event(request, "faq.updated", faq)
        messages.success(request, "FAQ updated.")
        return redirect("content:admin_faqs")
    return render(request, "content/admin_faq_form.html", {"form": form, "faq": faq})


@role_required(UserRole.ADMIN)
@require_POST
def faq_publish(request, pk):
    faq = get_object_or_404(FAQ, pk=pk)
    faq.is_published = not faq.is_published
    faq.save(update_fields=["is_published", "updated_at"])
    log_event(request, "faq.published" if faq.is_published else "faq.unpublished", faq)
    messages.success(request, "FAQ publication status updated.")
    return redirect("content:admin_faqs")


@role_required(UserRole.ADMIN)
@require_POST
def faq_delete(request, pk):
    faq = get_object_or_404(FAQ, pk=pk)
    question = faq.question
    faq.delete()
    log_event(request, "faq.deleted", None, {"question": question})
    messages.success(request, "FAQ deleted.")
    return redirect("content:admin_faqs")


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def site_settings(request):
    site = SiteSettings.current()
    form = SiteSettingsForm(request.POST or None, instance=site)
    if request.method == "POST" and form.is_valid():
        site = form.save()
        log_event(request, "site_settings.updated", site)
        messages.success(request, "Website contact and social settings updated.")
        return redirect("content:site_settings")
    return render(request, "content/site_settings.html", {"form": form, "site_settings": site})
