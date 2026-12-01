"""Transient presentation records for Twitch Helix and EventSub engagement."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from products.hub.twitch.engagement import POLL_STATES, PREDICTION_STATES


FAMILIES = ("poll", "prediction", "hype_train")
ENGAGEMENT_EVENTS = {
    f"channel.{family}.{phase}": (family, phase)
    for family in FAMILIES
    for phase in (("begin", "progress", "lock", "end") if family == "prediction"
                  else ("begin", "progress", "end"))
}


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _number(value):
    return value if type(value) is int and 0 <= value < 10**30 else None


def _date(value):
    try:
        date = datetime.fromisoformat(_text(value))
        return date if date.tzinfo is not None else None
    except ValueError:
        return None


@dataclass(frozen=True)
class EngagementRow:
    identifier: str
    title: str
    count: int | None
    points: int | None


@dataclass(frozen=True)
class EngagementView:
    identifier: str
    title: str
    status: str
    started: datetime | None
    deadline: datetime | None
    rows: tuple[EngagementRow, ...] = ()
    winner: str = ""
    level: int | None = None
    progress: int | None = None
    goal: int | None = None
    total: int | None = None


def engagement_view(family, raw, phase=""):
    if not isinstance(raw, dict) or not (identifier := _text(raw.get("id"))):
        return None
    if family == "hype_train":
        contributions = raw.get("top_contributions")
        rows = tuple(
            EngagementRow("", name, _number(row.get("total")), None)
            for row in contributions[:10]
            if isinstance(row, dict) and (name := _text(row.get("user_name") or row.get("user_login")))
        ) if isinstance(contributions, list) else ()
        return EngagementView(
            identifier, "Hype Train", "ENDED" if phase == "end" else "ACTIVE",
            _date(raw.get("started_at")), _date(raw.get("expires_at")), rows,
            level=_number(raw.get("level")), progress=_number(raw.get("progress")),
            goal=_number(raw.get("goal")), total=_number(raw.get("total")),
        )
    poll = family == "poll"
    status = _text(raw.get("status")).upper()
    if not status and phase in {"begin", "progress", "lock"}:
        status = "LOCKED" if phase == "lock" else "ACTIVE"
    title = _text(raw.get("title"))
    if not title or status not in (POLL_STATES if poll else PREDICTION_STATES):
        return None
    if phase == "end" and status in {"ACTIVE", "LOCKED"}:
        return None
    options = raw.get("choices" if poll else "outcomes")
    if not isinstance(options, list) or not 2 <= len(options) <= (5 if poll else 10):
        return None
    rows = tuple(
        EngagementRow(
            _text(row.get("id")), _text(row.get("title")),
            _number(row.get("votes" if poll else "users")),
            _number(row.get("channel_points_votes" if poll else "channel_points")),
        )
        for row in options if isinstance(row, dict)
    )
    if len(rows) != len(options) or any(not row.identifier or not row.title for row in rows):
        return None
    if len({row.identifier for row in rows}) != len(rows):
        return None
    started = _date(raw.get("started_at" if poll or phase else "created_at"))
    deadline = _date(raw.get("ends_at" if poll else "locks_at"))
    duration = _number(raw.get("duration" if poll else "prediction_window"))
    if not deadline and started and duration and duration <= 1800:
        try:
            deadline = started + timedelta(seconds=duration)
        except OverflowError:
            pass
    winner = _text(raw.get("winning_outcome_id")) if status == "RESOLVED" else ""
    return EngagementView(identifier, title, status, started, deadline, rows, winner)


def apply_engagement_event(previous, update):
    """An older notification must not reopen a completed item or roll back totals."""
    if previous is None:
        return update
    if previous.identifier != update.identifier:
        if previous.started and (update.started is None or update.started <= previous.started):
            return previous
        return update
    if previous.status not in {"ACTIVE", "LOCKED"} and update.status != previous.status:
        # Archiving a completed/terminated poll is a real forward transition.
        if update.status != "ARCHIVED" or previous.status not in {"COMPLETED", "TERMINATED"}:
            return previous
    if previous.status == "LOCKED" and update.status == "ACTIVE":
        return previous
    if previous.level is not None and update.level is not None and update.level < previous.level:
        return previous
    if previous.total is not None and update.total is not None and update.total < previous.total:
        return previous
    if (
        previous.level is not None and previous.level == update.level
        and previous.progress is not None and update.progress is not None
        and update.progress < previous.progress
    ):
        return previous
    by_id = {row.identifier: row for row in previous.rows}
    rows = []
    for row in update.rows:
        prior = by_id.get(row.identifier) if row.identifier else None
        if prior:
            row = replace(
                row,
                count=max(v for v in (row.count, prior.count) if v is not None)
                if row.count is not None or prior.count is not None else None,
                points=max(v for v in (row.points, prior.points) if v is not None)
                if row.points is not None or prior.points is not None else None,
            )
        rows.append(row)
    return replace(
        update, rows=tuple(rows) or previous.rows,
        started=update.started or previous.started,
        deadline=update.deadline or previous.deadline,
        winner=update.winner or previous.winner,
        level=update.level if update.level is not None else previous.level,
        total=update.total if update.total is not None else previous.total,
        progress=update.progress if update.progress is not None else previous.progress,
        goal=update.goal if update.goal is not None else previous.goal,
    )
