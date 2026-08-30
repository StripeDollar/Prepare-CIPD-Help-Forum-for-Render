"""Context builders shared by the public review pages."""

from django.db.models import Avg

from .models import Review


def approved_review_context():
    """Return only approved reviews and their public summary values."""
    reviews = Review.objects.filter(status=Review.Status.APPROVED).select_related("client")
    featured_reviews = list(reviews.filter(featured=True)[:5])
    if not featured_reviews:
        featured_reviews = list(reviews[:5])

    return {
        "reviews": reviews,
        "featured_reviews": featured_reviews,
        "average_rating": reviews.aggregate(value=Avg("rating"))["value"],
        "review_count": reviews.count(),
    }
