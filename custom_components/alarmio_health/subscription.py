"""Subscription state shown by Alarmio Health. Pure Python, no Home Assistant imports.

The server reports `state`, `expires_on`, `ends_on`, `days_left` on echo heartbeats. After a lapse no report can
arrive (the session token dies within 15 minutes and cannot be renewed), so "ended" is inferred from a rejected
heartbeat plus the last `ends_on` the server gave us.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

WARN_DAYS_PAID = 7
WARN_DAYS_TRIAL = 3
_WIRE_STATES = frozenset({"trial", "active", "grace", "lapsed"})
_MAX_DAYS = 36_500
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_RENEW = "Renew at alarmio.net."


@dataclass(frozen=True, slots=True)
class SubscriptionInfo:
    """One block as the server sent it."""

    state: str  # "trial" | "active" | "grace" | "lapsed"
    expires_on: date | None
    ends_on: date | None
    days_left: int | None


@dataclass(frozen=True, slots=True)
class SubscriptionView:
    """What to show today: `state` is unknown | trial | active | expiring | grace | ended."""

    state: str
    text: str
    expires_on: date | None = None
    ends_on: date | None = None
    days_left: int | None = None


_UNKNOWN = SubscriptionView("unknown", "")


def format_date(value: date) -> str:
    """"14 Dec 2026", independent of the system locale."""
    return f"{value.day} {_MONTHS[value.month - 1]} {value.year}"


def _parse_date(raw: Any) -> tuple[bool, date | None]:
    """(ok, value): None is fine, a non-ISO-date string or any other type is not."""
    if raw is None:
        return True, None
    if not isinstance(raw, str) or len(raw) != 10:
        return False, None
    try:
        return True, date.fromisoformat(raw)
    except ValueError:
        return False, None


def parse_subscription(raw: Any) -> SubscriptionInfo | None:
    """A validated block, or None: a block we cannot read is no block."""
    if not isinstance(raw, dict) or raw.get("state") not in _WIRE_STATES:
        return None
    ok_expires, expires_on = _parse_date(raw.get("expires_on"))
    ok_ends, ends_on = _parse_date(raw.get("ends_on"))
    days = raw.get("days_left")
    days_ok = days is None or (isinstance(days, int) and not isinstance(days, bool) and abs(days) <= _MAX_DAYS)
    if not (ok_expires and ok_ends and days_ok):
        return None
    return SubscriptionInfo(raw["state"], expires_on, ends_on, days)


def _when(days: int) -> str:
    if days <= 0:
        return "today"
    return "tomorrow" if days == 1 else f"in {days} days"


def _ended(info: SubscriptionInfo, days: int | None) -> SubscriptionView:
    last = info.ends_on or info.expires_on
    when = f"The subscription ended on {format_date(last)}." if last else "The subscription has ended."
    text = f"Alarmio has stopped serving this account. {when} {_RENEW}"
    return SubscriptionView("ended", text, info.expires_on, info.ends_on, days)


def assess(info: SubscriptionInfo | None, *, rejected: bool, today: date) -> SubscriptionView:
    """The view for `today`. Days are recomputed from the date, so a block stored yesterday is never one day stale."""
    if info is None:
        return _UNKNOWN
    days = (info.expires_on - today).days if info.expires_on is not None else info.days_left
    if info.state == "lapsed" or (rejected and info.ends_on is not None and info.ends_on < today):
        return _ended(info, days)
    if info.state == "grace":
        until = f"Alarmio keeps working until {format_date(info.ends_on)}. " if info.ends_on else ""
        return SubscriptionView("grace", f"Payment is overdue. {until}{_RENEW}", info.expires_on, info.ends_on, days)
    if days is not None and days < 0:
        return _UNKNOWN  # a stale report past its expiry: wait for the next heartbeat instead of guessing
    trial = info.state == "trial"
    expires = format_date(info.expires_on) if info.expires_on else None
    if days is not None and days <= (WARN_DAYS_TRIAL if trial else WARN_DAYS_PAID):
        if trial:
            text = f"Your trial ends on {expires} ({_when(days)})." if expires else "Your trial is ending."
        else:
            text = (
                f"Your subscription period ends on {expires} ({_when(days)}). "
                "Renew at alarmio.net to keep Alarmio running."
            )
        return SubscriptionView("expiring", text, info.expires_on, info.ends_on, days)
    if trial:
        text = f"Your trial ends on {expires}." if expires else "Your trial is active."
        return SubscriptionView("trial", text, info.expires_on, info.ends_on, days)
    text = f"Your subscription runs until {expires}." if expires else "Your subscription is active."
    return SubscriptionView("active", text, info.expires_on, info.ends_on, days)


class SubscriptionTracker:
    """Keeps the last good block (also across restarts, via to_dict/from_dict)."""

    def __init__(self, info: SubscriptionInfo | None = None) -> None:
        self.info = info

    def observe(self, raw: Any) -> bool:
        """Take a block from a reply; True when it changed what we hold. Garbage and absence change nothing."""
        parsed = parse_subscription(raw)
        if parsed is None or parsed == self.info:
            return False
        self.info = parsed
        return True

    def to_dict(self) -> dict[str, Any]:
        if self.info is None:
            return {}
        return {
            "state": self.info.state,
            "expires_on": self.info.expires_on.isoformat() if self.info.expires_on else None,
            "ends_on": self.info.ends_on.isoformat() if self.info.ends_on else None,
            "days_left": self.info.days_left,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> SubscriptionTracker:
        return cls(parse_subscription(raw))
