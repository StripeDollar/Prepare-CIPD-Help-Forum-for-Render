"""Deadline rules shared by orders, dashboards, reminders and templates.

Every order has two deadlines:

* the client deadline (``Order.deadline``), which the client chose, and
* the writer deadline (``Order.writer_deadline``), set earlier so the
  administrator has time to review the work before the client needs it.

During a revision both people work to the revision deadline instead.  The
server always decides whether something is late; browsers only display the
countdown.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

# Gap between the writer and client deadlines: 20% of the time available,
# never less than 3 hours or more than 24 hours, and never more than half
# the time left, so the writer always keeps most of the time.
WRITER_GAP_SHARE = 0.20
WRITER_GAP_MIN = timedelta(hours=3)
WRITER_GAP_MAX = timedelta(hours=24)

REVISION_DEFAULT = timedelta(hours=48)
CLIENT_MINIMUM_NOTICE = timedelta(hours=12)

# Countdown stages, used by the server-rendered first paint and by
# static/dashboard.js (keep the two in step).
DUE_SOON = timedelta(hours=24)
URGENT = timedelta(hours=6)

# Reminders sent by the send_order_deadline_warnings command.
WRITER_REMINDERS = (timedelta(hours=24), timedelta(hours=1))
ADMIN_CLIENT_DEADLINE_WARNING = timedelta(hours=12)

STAGE_LABELS = {
    "ok": "On track",
    "soon": "Due soon",
    "urgent": "Urgent",
    "overdue": "Overdue",
}


def suggest_writer_deadline(client_deadline: datetime, now: datetime | None = None) -> datetime:
    """Return the writer deadline for an order assigned at ``now``."""

    now = now or timezone.now()
    remaining = client_deadline - now
    if remaining <= timedelta(0):
        return client_deadline
    gap = remaining * WRITER_GAP_SHARE
    gap = max(WRITER_GAP_MIN, min(WRITER_GAP_MAX, gap))
    gap = min(gap, remaining / 2)
    # Round down to the minute so the deadline reads cleanly.
    return (client_deadline - gap).replace(second=0, microsecond=0)


def stage_for(seconds_remaining: float) -> str:
    if seconds_remaining < 0:
        return "overdue"
    if seconds_remaining < URGENT.total_seconds():
        return "urgent"
    if seconds_remaining < DUE_SOON.total_seconds():
        return "soon"
    return "ok"


def format_duration(delta: timedelta, *, seconds: bool = False) -> str:
    """Short human duration: ``2d 4h``, ``5h 12m``, ``8m``."""

    total = abs(int(delta.total_seconds()))
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if seconds:
        return f"{minutes}m {secs:02d}s"
    return f"{max(minutes, 1) if total else 0}m"


def timing_phrase(done_at: datetime, due_at: datetime, verb: str) -> tuple[str, bool]:
    """``("Submitted 5h 10m early", False)`` or ``("Delivered 2h late", True)``."""

    difference = due_at - done_at
    late = difference < timedelta(0)
    if abs(difference) < timedelta(minutes=1):
        return f"{verb} on time", False
    return f"{verb} {format_duration(difference)} {'late' if late else 'early'}", late


@dataclass
class DeadlineEntry:
    """One deadline line as a given person sees it."""

    label: str
    due: datetime | None
    ticking: bool = False
    result: str = ""
    late: bool = False
    stage: str = ""
    remaining: str = ""
    kind: str = "client"  # client | writer | revision

    @property
    def stage_label(self) -> str:
        return STAGE_LABELS.get(self.stage, "")

    @property
    def remaining_text(self) -> str:
        if not self.ticking:
            return ""
        return f"Overdue by {self.remaining}" if self.late else f"{self.remaining} left"

    @property
    def short_label(self) -> str:
        return {
            "Client deadline": "Client",
            "Writer deadline": "Writer",
            "Revision due": "Revision",
            "Time to deliver": "If assigned now",
        }.get(self.label, "")

    @property
    def css_state(self) -> str:
        if self.ticking:
            return self.stage
        if self.result:
            return "late" if self.late else "done"
        return "idle"


def active_revision(order):
    from .models import RevisionRequest

    cached = getattr(order, "_active_revision_cache", None)
    if cached is not None:
        return cached or None
    revision = (
        order.revision_requests.filter(
            status__in=[RevisionRequest.Status.OPEN, RevisionRequest.Status.IN_PROGRESS]
        )
        .order_by("-created_at")
        .first()
    )
    order._active_revision_cache = revision or False
    return revision


def client_facing_due(order):
    """The time the client is currently waiting for."""

    from .models import Order

    if order.status == Order.Status.REVISION:
        revision = active_revision(order)
        if revision and revision.due_at:
            return revision.due_at
    return order.deadline


def writer_due(order):
    """The time the assigned writer must submit by (falls back to the client deadline)."""

    return order.writer_deadline or order.deadline


def _ticking(label, due, now, kind):
    seconds = (due - now).total_seconds()
    stage = stage_for(seconds)
    remaining = format_duration(due - now)
    return DeadlineEntry(
        label=label,
        due=due,
        ticking=True,
        late=seconds < 0,
        stage=stage,
        remaining=remaining,
        kind=kind,
    )


def _latest_work_submission(order):
    from .models import OrderSubmission

    return (
        order.submissions.exclude(kind=OrderSubmission.SubmissionKind.DRAFT)
        .order_by("-submitted_at", "-pk")
        .first()
    )


def deadline_entries(order, user, now: datetime | None = None) -> list[DeadlineEntry]:
    """What ``user`` should see for ``order``'s deadlines right now."""

    from accounts.models import UserRole

    from .models import Order

    now = now or timezone.now()
    status = order.status
    is_admin = getattr(user, "is_administrator", False)
    role = getattr(user, "role", None)
    working = {Order.Status.ASSIGNED, Order.Status.IN_PROGRESS, Order.Status.REVISION}
    waiting_for_client = {
        Order.Status.AVAILABLE,
        Order.Status.ASSIGNED,
        Order.Status.IN_PROGRESS,
        Order.Status.AWAITING_REVIEW,
        Order.Status.REVISION,
    }
    entries: list[DeadlineEntry] = []

    if status == Order.Status.CANCELLED or not order.deadline:
        return [DeadlineEntry(label="Deadline", due=order.deadline)]

    # --- Writer -----------------------------------------------------------
    if role == UserRole.WRITER and not is_admin:
        if status == Order.Status.AVAILABLE:
            due = suggest_writer_deadline(order.deadline, now)
            entry = _ticking("Time to deliver", due, now, "writer")
            return [entry]
        if order.assigned_writer_id != getattr(user, "pk", None):
            return [DeadlineEntry(label="Deadline", due=None)]
        label = "Revision due" if status == Order.Status.REVISION else "Your deadline"
        if status in working:
            return [_ticking(label, writer_due(order), now, "revision" if status == Order.Status.REVISION else "writer")]
        submission = _latest_work_submission(order)
        due = (submission.writer_due_at if submission else None) or writer_due(order)
        entry = DeadlineEntry(label="Your deadline", due=due, kind="writer")
        if submission and submission.writer_due_at:
            entry.result, entry.late = timing_phrase(submission.submitted_at, submission.writer_due_at, "Submitted")
        return [entry]

    # --- Client and administrator: the client-facing deadline -------------
    client_label = "Revision due" if status == Order.Status.REVISION else ("Deadline" if not is_admin else "Client deadline")
    client_due = client_facing_due(order)
    if status in waiting_for_client and order.payment_status != Order.PaymentStatus.PENDING:
        entries.append(_ticking(client_label, client_due, now, "revision" if status == Order.Status.REVISION else "client"))
    else:
        entry = DeadlineEntry(label=client_label, due=client_due, kind="client")
        if status == Order.Status.COMPLETED and order.completed_at:
            entry.result, entry.late = timing_phrase(order.completed_at, client_due, "Delivered")
        entries.append(entry)

    # --- Administrator also sees the writer's deadline ---------------------
    if is_admin and order.assigned_writer_id and status != Order.Status.REVISION:
        if status in working:
            entries.append(_ticking("Writer deadline", writer_due(order), now, "writer"))
        else:
            submission = _latest_work_submission(order)
            entry = DeadlineEntry(label="Writer deadline", due=writer_due(order), kind="writer")
            if submission and submission.writer_due_at:
                entry.due = submission.writer_due_at
                entry.result, entry.late = timing_phrase(submission.submitted_at, submission.writer_due_at, "Submitted")
            entries.append(entry)
    return entries


def overdue_filter(now: datetime | None = None):
    """Q for orders whose writer has missed their current deadline."""

    from django.db.models import Q

    from .models import Order

    now = now or timezone.now()
    return Q(
        status__in=[Order.Status.ASSIGNED, Order.Status.IN_PROGRESS, Order.Status.REVISION],
        writer_deadline__lt=now,
    )


def on_time_q():
    """Completed orders that count as on time for the writer.

    Uses the writer's first finished submission against their deadline.
    Older orders, from before writer deadlines existed, fall back to the
    completion time against the client deadline.
    """

    from django.db.models import F, Q

    return Q(submitted_on_time=True) | Q(submitted_on_time__isnull=True, completed_at__lte=F("deadline"))
