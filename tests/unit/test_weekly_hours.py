from datetime import UTC, datetime, timedelta

import pytest

from app.modules.availability.services.availability import fits_weekly_hours

ZONE = "America/Santo_Domingo"
SUNDAY, MONDAY, THURSDAY, FRIDAY = 6, 0, 3, 4


def window(weekday, start, end):
    return {"weekday": weekday, "start_minute": start, "end_minute": end}


def fits(hours, local, minutes=60):
    """`local` is the time in Santo Domingo, always four hours behind UTC."""
    start = datetime.fromisoformat(local).replace(tzinfo=UTC) + timedelta(hours=4)
    return fits_weekly_hours(hours, start, start + timedelta(minutes=minutes), ZONE)


ALL_DAY = [window(day, 0, 1440) for day in range(7)]


@pytest.mark.parametrize("local", ["2026-12-31T23:30", "2026-12-31T23:00", "2027-01-01T00:00", "2027-01-03T23:30"])
def test_all_day_hours_cover_midnight(local):
    assert fits(ALL_DAY, local)


def test_a_visit_past_midnight_needs_both_days():
    night, dawn = window(THURSDAY, 1200, 1440), window(FRIDAY, 0, 120)
    assert fits([night, dawn], "2026-12-31T23:30")
    assert not fits([night], "2026-12-31T23:30")
    assert not fits([dawn], "2026-12-31T23:30")
    assert not fits([window(THURSDAY, 1200, 1439), dawn], "2026-12-31T23:30")
    assert not fits([night, window(FRIDAY, 1, 120)], "2026-12-31T23:30")
    assert not fits([night, window(FRIDAY, 0, 29)], "2026-12-31T23:30")
    assert fits([night, window(FRIDAY, 0, 30)], "2026-12-31T23:30")


def test_sunday_night_continues_on_monday():
    assert fits([window(SUNDAY, 1200, 1440), window(MONDAY, 0, 60)], "2027-01-03T23:30")


def test_ending_exactly_at_midnight_needs_only_that_day():
    assert fits([window(THURSDAY, 1200, 1440)], "2026-12-31T23:00")


def test_a_daytime_visit_keeps_its_limits():
    morning = [window(THURSDAY, 480, 720)]
    assert fits(morning, "2026-12-31T08:00") and fits(morning, "2026-12-31T11:00")
    assert not fits(morning, "2026-12-31T07:59") and not fits(morning, "2026-12-31T11:01")
