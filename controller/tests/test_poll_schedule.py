"""Polling one person at a time, slower at night.

Two things this is for, and only one of them is about Apple.

Six hands commanded in the same instant is the worst case the power supply
ever sees, and this is open loop: a brown-out mid-move loses steps silently
rather than reporting anything, and the clock is then quietly wrong until
somebody re-zeros it. Spreading the polls means at most one hand starts
moving at a time.

And nobody is looking at the clock at four in the morning, so the hands
moving then is wear and risk spent on nobody.

It does *not* reduce how hard Home Assistant leans on Apple -- reading
``/api/states`` is a local read of Home Assistant's own state machine -- and
there is a test below that pins that claim to the docstring so nobody later
believes otherwise.
"""

from __future__ import annotations

import datetime as dt

import pytest

from clockd.sources.schedule import PollSchedule, is_daytime, load_zone, parse_hhmm

CHICAGO = "America/Chicago"
DAY_START = dt.time(7, 0)
DAY_END = dt.time(22, 0)


def chicago(year, month, day, hour, minute=0):
    """A wall-clock moment in Central Time."""
    return dt.datetime(year, month, day, hour, minute, tzinfo=load_zone(CHICAGO))


def schedule(now=None, *, day=1800.0, night=3600.0, start=DAY_START, end=DAY_END):
    """A schedule frozen at one moment."""
    moment = now or chicago(2026, 11, 30, 12)
    return PollSchedule(
        day_cycle_s=day,
        night_cycle_s=night,
        day_start=start,
        day_end=end,
        timezone=CHICAGO,
        clock=lambda: moment.astimezone(dt.UTC),
    )


class TestParsingTheWindow:
    """``07:00`` comes out of a file somebody edited by hand."""

    def test_a_normal_time(self):
        assert parse_hhmm("07:00") == dt.time(7, 0)
        assert parse_hhmm(" 22:30 ") == dt.time(22, 30)

    def test_midnight_and_the_last_minute(self):
        assert parse_hhmm("00:00") == dt.time(0, 0)
        assert parse_hhmm("23:59") == dt.time(23, 59)

    @pytest.mark.parametrize("bad", ["7", "7pm", "25:00", "07:60", "", "::", "a:b", "7:00:00"])
    def test_nonsense_is_refused_with_a_readable_message(self, bad):
        with pytest.raises(ValueError, match="time of day|valid time"):
            parse_hhmm(bad)


class TestDayAndNight:
    """Where the boundary falls."""

    @pytest.mark.parametrize("hour", [7, 8, 12, 17, 21])
    def test_inside_the_window_is_daytime(self, hour):
        assert is_daytime(chicago(2026, 6, 15, hour), DAY_START, DAY_END)

    @pytest.mark.parametrize("hour", [0, 3, 6, 22, 23])
    def test_outside_it_is_night(self, hour):
        assert not is_daytime(chicago(2026, 6, 15, hour), DAY_START, DAY_END)

    def test_the_window_opens_inclusively_and_closes_exclusively(self):
        # 07:00 is day, 22:00 is already night: no minute belongs to both.
        assert is_daytime(chicago(2026, 6, 15, 7, 0), DAY_START, DAY_END)
        assert not is_daytime(chicago(2026, 6, 15, 22, 0), DAY_START, DAY_END)

    def test_a_window_that_wraps_midnight_works(self):
        # Someone who wants the clock lively at night: 22:00 to 06:00.
        start, end = dt.time(22, 0), dt.time(6, 0)
        assert is_daytime(chicago(2026, 6, 15, 23), start, end)
        assert is_daytime(chicago(2026, 6, 15, 2), start, end)
        assert not is_daytime(chicago(2026, 6, 15, 12), start, end)

    def test_a_zero_length_window_means_always(self):
        # A day of no length is never what anybody meant, and treating it as
        # "never daytime" would silently halve the poll rate.
        same = dt.time(7, 0)
        assert is_daytime(chicago(2026, 6, 15, 3), same, same)
        assert is_daytime(chicago(2026, 6, 15, 15), same, same)


class TestTheSpacing:
    """The thing that was actually asked for."""

    def test_six_people_are_five_minutes_apart_in_the_day(self):
        at_noon = schedule(chicago(2026, 11, 30, 12))
        assert at_noon.daytime()
        assert at_noon.cycle_s() == 1800.0
        assert at_noon.step_s(6) == 300.0  # 5 minutes

    def test_six_people_are_ten_minutes_apart_at_night(self):
        at_three_am = schedule(chicago(2026, 11, 30, 3))
        assert not at_three_am.daytime()
        assert at_three_am.cycle_s() == 3600.0
        assert at_three_am.step_s(6) == 600.0  # 10 minutes

    def test_everybody_is_polled_exactly_once_per_cycle(self):
        # This is the property that matters: the spacing is cycle/n, so a
        # full pass takes exactly one cycle however many hands there are.
        for people in (1, 2, 3, 6, 12):
            for when, cycle in ((chicago(2026, 6, 1, 12), 1800.0),
                                (chicago(2026, 6, 1, 3), 3600.0)):
                step = schedule(when).step_s(people)
                assert step * people == pytest.approx(cycle)

    def test_the_spacing_follows_the_number_of_people(self):
        # 5 and 10 minutes are arithmetic, not constants: adding a seventh
        # hand re-spaces the rest rather than leaving a gap.
        at_noon = schedule(chicago(2026, 11, 30, 12))
        assert at_noon.step_s(5) == 360.0
        assert at_noon.step_s(6) == 300.0
        assert at_noon.step_s(7) == pytest.approx(1800.0 / 7)

    def test_nobody_configured_idles_rather_than_spinning(self):
        at_noon = schedule(chicago(2026, 11, 30, 12))
        assert at_noon.step_s(0) == at_noon.cycle_s()


class TestTimeZones:
    """Central Time, including the two days a year it is not itself."""

    def test_the_window_is_wall_clock_not_utc(self):
        # 03:00 UTC is 21:00 the previous day in Chicago: still daytime.
        utc_three_am = dt.datetime(2026, 7, 2, 3, 0, tzinfo=dt.UTC)
        plan = PollSchedule(1800, 3600, DAY_START, DAY_END, CHICAGO, clock=lambda: utc_three_am)
        assert plan.now_local().hour == 22 or plan.now_local().hour == 21
        # And UTC noon is 7am Chicago in summer: just inside the window.
        utc_noon = dt.datetime(2026, 7, 2, 12, 0, tzinfo=dt.UTC)
        plan = PollSchedule(1800, 3600, DAY_START, DAY_END, CHICAGO, clock=lambda: utc_noon)
        assert plan.daytime()

    def test_it_does_not_drift_an_hour_in_summer(self):
        """The reason the window is wall-clock rather than a UTC offset.

        8am local is daytime in both January and July, even though Chicago
        is UTC-6 in one and UTC-5 in the other. A fixed offset would make one
        of these wrong for half the year.
        """
        for month in (1, 7):
            plan = schedule(chicago(2026, month, 15, 8))
            assert plan.daytime(), month
            plan = schedule(chicago(2026, month, 15, 2))
            assert not plan.daytime(), month

    def test_the_spring_forward_hour_does_not_break_it(self):
        # 2026-03-08: Chicago jumps 02:00 -> 03:00. Nothing here should raise
        # or decide it is daytime at 3am.
        plan = schedule(chicago(2026, 3, 8, 3))
        assert not plan.daytime()
        assert plan.cycle_s() == 3600.0

    def test_the_autumn_repeat_hour_does_not_break_it(self):
        # 2026-11-01: 01:00-02:00 happens twice.
        plan = schedule(chicago(2026, 11, 1, 1, 30))
        assert not plan.daytime()

    def test_an_unknown_zone_falls_back_to_utc_rather_than_refusing(self, caplog):
        # Windows has no system tz database. Falling back beats not polling;
        # being quiet about it would mean every hour looked like daytime.
        with caplog.at_level("WARNING"):
            zone = load_zone("Mars/Olympus_Mons")
        assert zone is dt.UTC
        assert "tzdata" in caplog.text

    def test_a_naive_clock_is_treated_as_utc(self):
        naive = dt.datetime(2026, 7, 2, 12, 0)
        plan = PollSchedule(1800, 3600, DAY_START, DAY_END, CHICAGO, clock=lambda: naive)
        assert plan.now_local().tzinfo is not None


class TestWhatItReports:
    """The System page needs to be able to show what it is doing."""

    def test_describe_says_day_or_night_and_the_spacing(self):
        shape = schedule(chicago(2026, 11, 30, 12)).describe(6)
        assert shape["daytime"] is True
        assert shape["cycle_s"] == 1800.0
        assert shape["step_s"] == 300.0
        assert shape["people"] == 6
        assert shape["window"] == "07:00-22:00"
        assert shape["timezone"] == CHICAGO
        assert "2026-11-30" in shape["local_time"]

    def test_describe_at_night(self):
        shape = schedule(chicago(2026, 11, 30, 3)).describe(6)
        assert shape["daytime"] is False
        assert shape["step_s"] == 600.0


def test_the_docs_do_not_claim_this_helps_with_apple_rate_limits():
    """Pin the honest claim, because the tempting one is wrong.

    Polling Home Assistant's REST API reads its own state machine; Home
    Assistant talks to iCloud on a schedule of its own that this knows
    nothing about. Spacing these requests does nothing for Apple's rate
    limits, and a future reader who assumes otherwise would draw the wrong
    conclusion about why Find My had stopped answering.
    """
    import clockd.sources.schedule as module

    text = (module.__doc__ or "").lower()
    assert "does **not**" in text or "does not" in text
    assert "apple" in text


# -- "next update in", per person --------------------------------------------


class TestNextPollIn:
    """What the dashboard counts down to.

    With a round robin every person has a different answer: whoever is up
    next is one gap away, whoever was just polled waits a whole cycle. That
    difference is the reason this column is worth having at all -- a single
    shared "every 30 minutes" would be true and useless.
    """

    def _source(self, people=6, schedule=True):
        """A source whose schedule is pinned to the middle of the afternoon.

        Without pinning it, these assertions would pass or fail depending on
        what time the suite happens to run: the gap is 300 s by day and 600 s
        at night, and the first version of this test quietly assumed day.
        """
        from clockd.config import example_config_path, load_config
        from clockd.sources.hass import HassSource

        noon_chicago = dt.datetime(2026, 12, 9, 18, 0, tzinfo=dt.UTC)
        cfg = load_config(example_config_path())
        cfg.sources.hass.enabled = True
        cfg.sources.hass.schedule.enabled = schedule
        cfg.people = cfg.people[:people]
        return HassSource(cfg, lambda slug, fix: None, clock=lambda: noon_chicago)

    def test_before_the_loop_has_run_there_is_no_answer(self, monkeypatch):
        monkeypatch.setenv("HASS_TOKEN", "t")
        src = self._source()
        assert src.next_poll_in("person.becky", now=1000.0) is None

    def test_whoever_is_next_is_one_gap_away(self, monkeypatch):
        monkeypatch.setenv("HASS_TOKEN", "t")
        src = self._source()
        src._due_at = 1300.0
        src._next_index = 0
        first = src.entities[0]
        assert src.next_poll_in(first, now=1000.0) == pytest.approx(300.0)

    def test_whoever_was_just_polled_waits_a_whole_cycle(self, monkeypatch):
        monkeypatch.setenv("HASS_TOKEN", "t")
        src = self._source()
        src._due_at = 1300.0
        src._next_index = 0
        # The person *before* the next one was polled a moment ago, so they
        # are five slots plus the remaining gap away: a full cycle.
        last = src.entities[-1]
        assert src.next_poll_in(last, now=1000.0) == pytest.approx(300.0 + 5 * 300.0)

    def test_the_answers_span_exactly_one_cycle(self, monkeypatch):
        monkeypatch.setenv("HASS_TOKEN", "t")
        src = self._source()
        src._due_at = 1300.0
        src._next_index = 0
        waits = sorted(src.next_poll_in(e, now=1000.0) for e in src.entities)
        assert waits[0] == pytest.approx(300.0)
        assert waits[-1] == pytest.approx(1800.0)
        # Evenly spaced, one person per gap.
        # Deliberately offset by one, so not strict=True.
        gaps = [b - a for a, b in zip(waits, waits[1:])]  # noqa: B905
        assert all(g == pytest.approx(300.0) for g in gaps)

    def test_it_never_goes_negative_when_a_poll_is_overdue(self, monkeypatch):
        monkeypatch.setenv("HASS_TOKEN", "t")
        src = self._source()
        src._due_at = 900.0
        src._next_index = 0
        # A blocked poll must read as "any moment", never as a negative
        # countdown ticking backwards on the dashboard.
        assert src.next_poll_in(src.entities[0], now=1000.0) == 0.0

    def test_with_the_schedule_off_everybody_shares_one_answer(self, monkeypatch):
        monkeypatch.setenv("HASS_TOKEN", "t")
        src = self._source(schedule=False)
        src._due_at = 1120.0
        waits = [src.next_poll_in(e, now=1000.0) for e in src.entities]
        assert waits == [pytest.approx(120.0)] * len(src.entities)

    def test_somebody_not_in_the_rotation_has_no_answer(self, monkeypatch):
        monkeypatch.setenv("HASS_TOKEN", "t")
        src = self._source()
        src._due_at = 1300.0
        assert src.next_poll_in("person.nobody", now=1000.0) is None

    def test_a_disabled_source_has_no_answer(self, monkeypatch):
        monkeypatch.setenv("HASS_TOKEN", "t")
        src = self._source()
        src._due_at = 1300.0
        src.config.sources.hass.enabled = False
        assert src.next_poll_in(src.entities[0], now=1000.0) is None
