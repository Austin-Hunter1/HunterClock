"""When to ask Home Assistant where each person is.

Polling every person at once, on one fixed interval, is the obvious thing and
it is wrong in two ways on this clock.

**It moves every hand at the same instant.**  Six steppers accelerating
together is the worst case the power supply ever sees, and this is an
open-loop system with no encoders: a brown-out mid-move does not report an
error, it silently loses steps and the clock is quietly wrong until somebody
re-zeros it.  Spreading the polls guarantees that at most one hand starts
moving at a time.

**It is the same at four in the morning as at noon.**  Nobody is looking at
the clock at 4 am, and the hands moving then costs the same wear and the same
risk as moving at noon, for nobody.

So the schedule is a round-robin: one person polled every ``cycle / n``
seconds, so each person is refreshed once per cycle and no two land together.
With the six people this clock has, a 30-minute daytime cycle puts them five
minutes apart and a 60-minute night cycle puts them ten.  Those numbers fall
out of the arithmetic rather than being written down anywhere, so adding or
removing a hand re-spaces the rest automatically.

One thing this deliberately does **not** claim: it does not reduce how hard
Home Assistant leans on Apple.  Reading ``/api/states/person.x`` is a local
read of Home Assistant's own state machine; Home Assistant polls iCloud on its
own schedule, which this knows nothing about.  What it changes is how often
*this clock* acts on what it finds.
"""

from __future__ import annotations

import datetime as dt
import logging

log = logging.getLogger(__name__)

#: Used when the configured zone cannot be loaded.  Not a silent fallback: the
#: caller logs it once, loudly, because a clock that thinks it is permanently
#: daytime polls twice as often as asked for ever.
UTC = dt.UTC


def parse_hhmm(text: str) -> dt.time:
    """Parse ``"07:00"`` into a :class:`datetime.time`.

    Raises:
        ValueError: with a message naming the offending value, because this
            comes from a config file somebody edited by hand.
    """
    parts = text.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"{text!r} is not a time of day; use HH:MM, e.g. 07:00")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        raise ValueError(f"{text!r} is not a time of day; use HH:MM, e.g. 07:00") from None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{text!r} is not a valid time of day")
    return dt.time(hour, minute)


def load_zone(name: str):
    """Load a time zone, falling back to UTC with a warning.

    ``zoneinfo`` reads the operating system's time zone database, which
    Windows does not have.  The ``tzdata`` package supplies one and is a
    dependency for that reason, but a stripped-down install can still arrive
    here with neither.  Falling back is better than refusing to poll at all;
    being quiet about it is not, because every hour would then be treated as
    daytime.
    """
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception as exc:
        log.warning(
            "cannot load time zone %r (%s); day and night will be decided in UTC, "
            "so the daytime window will be wrong. Install the 'tzdata' package.",
            name,
            exc,
        )
        return UTC


def is_daytime(when: dt.datetime, start: dt.time, end: dt.time) -> bool:
    """Whether a local time falls inside the daytime window.

    Handles a window that wraps past midnight (``22:00`` to ``06:00``), which
    is what you get if somebody decides the clock is for the night owls.  A
    window whose start and end are equal is treated as *always daytime*, since
    a zero-length day is never what anybody meant by it.

    Args:
        when: A local (not UTC) time.
        start: First moment of the daytime window, inclusive.
        end: End of the daytime window, exclusive.
    """
    now = when.time()
    if start == end:
        return True
    if start < end:
        return start <= now < end
    # Wraps midnight: daytime is [start, 24:00) plus [00:00, end).
    return now >= start or now < end


class PollSchedule:
    """Decides how long to wait before asking about the next person.

    Args:
        day_cycle_s: How long one full pass over everybody takes in the day.
        night_cycle_s: The same at night.
        day_start: Local time the daytime window opens.
        day_end: Local time it closes.
        timezone: IANA name, e.g. ``America/Chicago``.  The window is in local
            wall-clock time, so it follows daylight saving rather than
            drifting an hour twice a year.
        clock: Returns the current UTC time.  Injected so tests can run a year
            of schedule in a millisecond.
    """

    def __init__(
        self,
        day_cycle_s: float,
        night_cycle_s: float,
        day_start: dt.time,
        day_end: dt.time,
        timezone: str = "America/Chicago",
        clock=None,
    ):
        self.day_cycle_s = float(day_cycle_s)
        self.night_cycle_s = float(night_cycle_s)
        self.day_start = day_start
        self.day_end = day_end
        self.timezone_name = timezone
        self.zone = load_zone(timezone)
        self._clock = clock if clock is not None else (lambda: dt.datetime.now(UTC))

    def now_local(self) -> dt.datetime:
        """The current time in the configured zone."""
        moment = self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.astimezone(self.zone)

    def daytime(self, when: dt.datetime | None = None) -> bool:
        """Whether it is currently inside the daytime window."""
        return is_daytime(when or self.now_local(), self.day_start, self.day_end)

    def cycle_s(self, when: dt.datetime | None = None) -> float:
        """How long a full pass over everybody should take, right now."""
        return self.day_cycle_s if self.daytime(when) else self.night_cycle_s

    def step_s(self, people: int, when: dt.datetime | None = None) -> float:
        """How long to wait before polling the next person.

        With six people and a 30-minute daytime cycle this is 300 s, so the
        hands are five minutes apart; at night it is 600 s and they are ten
        apart.  Those are consequences of the cycle lengths, not constants.

        Args:
            people: How many entities are in the rotation.
            when: Local time to decide day or night by; defaults to now.

        Returns:
            Seconds.  With nobody to poll, the whole cycle, so the loop idles
            instead of spinning.
        """
        cycle = self.cycle_s(when)
        if people <= 0:
            return cycle
        return cycle / people

    def describe(self, people: int) -> dict:
        """A snapshot for the System page and the logs."""
        local = self.now_local()
        day = self.daytime(local)
        return {
            "timezone": self.timezone_name,
            "local_time": local.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "daytime": day,
            "window": "{}-{}".format(
                self.day_start.strftime("%H:%M"), self.day_end.strftime("%H:%M")
            ),
            "cycle_s": self.cycle_s(local),
            "step_s": self.step_s(people, local),
            "people": people,
        }
