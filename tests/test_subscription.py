"""Subscription block parsing and assessment (pure)."""

from datetime import date

import pytest

from custom_components.alarmio_health.subscription import (
    SubscriptionInfo,
    SubscriptionTracker,
    assess,
    format_date,
    parse_subscription,
)

TODAY = date(2026, 12, 2)


def raw(**over):
    base = {"state": "active", "expires_on": "2026-12-14", "ends_on": "2026-12-17", "days_left": 12}
    base.update(over)
    return base


def info(**over):
    parsed = parse_subscription(raw(**over))
    assert parsed is not None
    return parsed


def test_format_date_is_locale_independent():
    assert format_date(date(2026, 12, 4)) == "4 Dec 2026"
    assert format_date(date(2027, 1, 31)) == "31 Jan 2027"


def test_a_valid_block_parses():
    assert parse_subscription(raw()) == SubscriptionInfo("active", date(2026, 12, 14), date(2026, 12, 17), 12)


def test_missing_optional_fields_are_none():
    assert parse_subscription({"state": "active"}) == SubscriptionInfo("active", None, None, None)


@pytest.mark.parametrize(
    "bad",
    [None, "active", [], {"state": "gone"}, {"state": None}, raw(expires_on="14/12/2026"), raw(expires_on=20261214),
     raw(ends_on="2026-13-40"), raw(days_left=True), raw(days_left=1.5), raw(days_left="12"), raw(days_left=10**6)],
)
def test_anything_malformed_is_no_block(bad):
    assert parse_subscription(bad) is None


def test_a_far_future_active_subscription_is_quiet():
    view = assess(info(), rejected=False, today=TODAY)
    assert (view.state, view.days_left) == ("active", 12)
    assert view.text == "Your subscription runs until 14 Dec 2026."


def test_no_expiry_is_active_without_a_date():
    view = assess(info(expires_on=None, ends_on=None, days_left=None), rejected=False, today=TODAY)
    assert (view.state, view.text) == ("active", "Your subscription is active.")


@pytest.mark.parametrize(
    ("expires", "state"), [("2026-12-10", "active"), ("2026-12-09", "expiring"), ("2026-12-02", "expiring")]
)
def test_the_paid_warning_starts_at_seven_days(expires, state):
    assert assess(info(expires_on=expires), rejected=False, today=TODAY).state == state


def test_expiring_text_names_the_date_the_distance_and_where_to_renew():
    view = assess(info(expires_on="2026-12-07"), rejected=False, today=TODAY)
    assert view.text == (
        "Your subscription period ends on 7 Dec 2026 (in 5 days). Renew at alarmio.net to keep Alarmio running."
    )


def test_expiring_today_and_tomorrow_read_naturally():
    assert "(today)" in assess(info(expires_on="2026-12-02"), rejected=False, today=TODAY).text
    assert "(tomorrow)" in assess(info(expires_on="2026-12-03"), rejected=False, today=TODAY).text


def test_a_trial_is_quiet_until_three_days_then_expiring():
    far = assess(info(state="trial", expires_on="2026-12-06", ends_on="2026-12-06"), rejected=False, today=TODAY)
    assert (far.state, far.text) == ("trial", "Your trial ends on 6 Dec 2026.")
    near = assess(info(state="trial", expires_on="2026-12-05", ends_on="2026-12-05"), rejected=False, today=TODAY)
    assert (near.state, near.text) == ("expiring", "Your trial ends on 5 Dec 2026 (in 3 days).")


def test_grace_names_the_last_day_of_service():
    view = assess(
        info(state="grace", expires_on="2026-12-01", ends_on="2026-12-04", days_left=-1), rejected=False, today=TODAY
    )
    assert (view.state, view.text) == (
        "grace", "Payment is overdue. Alarmio keeps working until 4 Dec 2026. Renew at alarmio.net."
    )


def test_a_lapsed_block_is_ended_even_though_the_heartbeat_worked():
    view = assess(
        info(state="lapsed", expires_on="2026-11-20", ends_on="2026-11-23", days_left=-12), rejected=False, today=TODAY
    )
    assert view.state == "ended" and "ended on 23 Nov 2026" in view.text and view.text.endswith("Renew at alarmio.net.")


def test_rejected_after_the_last_day_is_ended():
    view = assess(info(expires_on="2026-11-30", ends_on="2026-12-01", days_left=0), rejected=True, today=TODAY)
    assert view.state == "ended" and "ended on 1 Dec 2026" in view.text


def test_rejected_before_the_last_day_is_something_else_not_ended():
    view = assess(info(), rejected=True, today=TODAY)
    assert view.state == "active", "a rejected session with service still running is a different problem"


def test_past_the_last_day_without_a_rejection_is_not_called_ended():
    """Heartbeats are flowing, so an old report is just stale: ended needs the rejection as evidence."""
    view = assess(info(expires_on="2026-11-20", ends_on="2026-11-23", days_left=3), rejected=False, today=TODAY)
    assert view.state == "unknown" and view.text == ""


def test_a_stale_report_past_expiry_waits_for_the_next_one():
    view = assess(info(expires_on="2026-12-01", ends_on="2026-12-04"), rejected=False, today=TODAY)
    assert view.state == "unknown" and view.text == ""


def test_days_are_recomputed_from_the_date_not_the_stale_count():
    view = assess(info(expires_on="2026-12-14", days_left=12), rejected=False, today=date(2026, 12, 10))
    assert (view.state, view.days_left) == ("expiring", 4)


def test_no_info_is_unknown():
    view = assess(None, rejected=False, today=TODAY)
    assert (view.state, view.text, view.days_left) == ("unknown", "", None)


def test_the_tracker_keeps_the_last_good_block_and_reports_changes():
    tracker = SubscriptionTracker()
    assert tracker.observe(raw()) is True
    assert tracker.observe(raw()) is False, "an identical block is not a change"
    assert tracker.observe({"state": "nonsense"}) is False and tracker.info == info()
    assert tracker.observe(None) is False and tracker.info == info()
    assert tracker.observe(raw(state="grace", days_left=-1)) is True


def test_the_tracker_round_trips_through_storage():
    tracker = SubscriptionTracker()
    tracker.observe(raw())
    restored = SubscriptionTracker.from_dict(tracker.to_dict())
    assert restored.info == tracker.info
    assert SubscriptionTracker.from_dict(None).info is None
    assert SubscriptionTracker.from_dict({"state": "garbage"}).info is None
    assert SubscriptionTracker().to_dict() == {}
