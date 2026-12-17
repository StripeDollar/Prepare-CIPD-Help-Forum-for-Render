"""Writer and learner ratings built from completed, reviewed orders.

Writer rating (shown as a percentage, for example 100%, 94% or 78%):

* Client satisfaction (70%): the average star rating learners gave on the
  writer's reviewed orders, as a percentage of five stars (4.7 stars = 94%).
* Right first time (15%): the share of the writer's completed orders that
  needed no revision. Declined revision requests do not count against them.
* Completion (15%): completed orders as a share of completed plus cancelled
  orders that were assigned to the writer.

A writer has no rating until at least one learner has reviewed their work, so
a new writer is never shown as 0%. Removing or editing a review in the
administration area updates the rating straight away, because it is always
calculated from the reviews that are currently published.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Avg, Count

SATISFACTION_WEIGHT = 0.70
FIRST_TIME_WEIGHT = 0.15
COMPLETION_WEIGHT = 0.15


@dataclass(frozen=True)
class WriterRating:
    score: int | None
    review_count: int
    average_stars: float | None
    satisfaction_percent: int | None
    completed_count: int
    revised_count: int
    cancelled_count: int
    first_time_percent: int
    completion_percent: int

    @property
    def has_score(self) -> bool:
        return self.score is not None

    @property
    def display(self) -> str:
        return f"{self.score}%" if self.score is not None else "No rating yet"


@dataclass(frozen=True)
class ClientRating:
    review_count: int
    average_stars: float | None

    @property
    def percent(self) -> int | None:
        if self.average_stars is None:
            return None
        return round(self.average_stars / 5 * 100)

    @property
    def display(self) -> str:
        return f"{self.percent}%" if self.percent is not None else "No rating yet"


def writer_rating(writer) -> WriterRating:
    from orders.models import Order, RevisionRequest

    from .models import Review

    reviews = Review.objects.filter(writer=writer, status=Review.Status.APPROVED).aggregate(
        count=Count("id"), average=Avg("rating")
    )
    review_count = reviews["count"] or 0
    average = float(reviews["average"]) if reviews["average"] is not None else None

    completed = Order.objects.filter(assigned_writer=writer, status=Order.Status.COMPLETED)
    completed_count = completed.count()
    revised_count = (
        completed.filter(
            revision_requests__status__in=[
                RevisionRequest.Status.OPEN,
                RevisionRequest.Status.IN_PROGRESS,
                RevisionRequest.Status.RESOLVED,
            ]
        )
        .distinct()
        .count()
    )
    cancelled_count = Order.objects.filter(assigned_writer=writer, status=Order.Status.CANCELLED).count()

    first_time = ((completed_count - revised_count) / completed_count * 100) if completed_count else 100.0
    finished = completed_count + cancelled_count
    completion = (completed_count / finished * 100) if finished else 100.0

    if average is None:
        satisfaction = None
        score = None
    else:
        satisfaction = average / 5 * 100
        score = round(
            SATISFACTION_WEIGHT * satisfaction
            + FIRST_TIME_WEIGHT * first_time
            + COMPLETION_WEIGHT * completion
        )
        score = max(0, min(100, score))

    return WriterRating(
        score=score,
        review_count=review_count,
        average_stars=round(average, 1) if average is not None else None,
        satisfaction_percent=round(satisfaction) if satisfaction is not None else None,
        completed_count=completed_count,
        revised_count=revised_count,
        cancelled_count=cancelled_count,
        first_time_percent=round(first_time),
        completion_percent=round(completion),
    )


def client_rating(client) -> ClientRating:
    from .models import WriterFeedback

    values = WriterFeedback.objects.filter(client=client).aggregate(count=Count("id"), average=Avg("rating"))
    average = float(values["average"]) if values["average"] is not None else None
    return ClientRating(
        review_count=values["count"] or 0,
        average_stars=round(average, 1) if average is not None else None,
    )
