"""The Home Assistant source against a realistic fake Home Assistant.

Apple has no public Find My API, so the route from an iPhone to this clock runs
Find My -> iCloud -> Home Assistant's iCloud integration -> a ``device_tracker``
entity -> a ``person`` entity -> this source.  That makes the exact shape of
those payloads part of the contract, so these tests serve the real thing: the
attribute names, the ``source_type``, the ISO timestamps and the failure modes
that integration actually produces.

The fake serves ``person.`` entities, because that is what
``config/clock.example.yaml`` points at and therefore what most clocks will
actually poll.  A person entity is Home Assistant's own aggregate over
somebody's trackers and carries the same ``latitude``/``longitude``, plus a
``source`` naming the tracker it is currently following.  The bare
``device_tracker`` payload is covered too -- somebody with no person entity
has to use one -- but it is no longer the default.

The fake is a FastAPI app driven through httpx's ASGI transport, so the real
HTTP code path runs -- headers, status codes, JSON decoding -- without a port.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException

from clockd.sources.hass import HassSource

TOKEN = "a-long-lived-access-token"

# Positions from the spec's table, so the angles are checkable.
POSITIONS = {
    "person.becky": (44.9109, -93.5017, 65),
    "person.evan": (52.2297, 21.0122, 120),
    "person.elijah": (44.9537, -93.0900, 35),
    "person.caleb": (41.8661, -88.1070, 1500),
    "person.austin": (40.0150, -105.2705, 10),
    "person.micah": (44.5646, -123.2620, 65),
}


def device_tracker_state(entity_id: str, lat, lon, accuracy, **overrides):
    """A payload shaped like Home Assistant's iCloud integration produces.

    Attribute names matter: ``latitude``/``longitude``/``gps_accuracy`` are what
    a gps-type device_tracker exposes, and getting one wrong means a hand that
    never moves.
    """
    state = {
        "entity_id": entity_id,
        "state": "not_home",
        "attributes": {
            "source_type": "gps",
            "latitude": lat,
            "longitude": lon,
            "gps_accuracy": accuracy,
            "altitude": 280,
            "vertical_accuracy": 10,
            "battery_level": 82,
            "battery_status": "NotCharging",
            "device_status": "online",
            "low_power_mode": False,
            "device_name": entity_id.split(".")[1],
            "device_model": "iPhone15,2",
            "friendly_name": entity_id.split(".")[1].replace("_", " ").title(),
        },
        "last_changed": datetime.now(UTC).isoformat(),
        "last_updated": datetime.now(UTC).isoformat(),
        "context": {"id": "01HV", "parent_id": None, "user_id": None},
    }
    state["attributes"].update(overrides.pop("attributes", {}))
    state.update(overrides)
    return state


def person_state(entity_id: str, lat, lon, accuracy, **overrides):
    """A payload shaped like a Home Assistant ``person`` entity.

    The same position attributes a tracker carries, plus the two that make a
    person entity worth preferring: ``source``, the tracker it is following at
    this moment, and ``device_trackers``, every tracker it could fall back to.
    """
    who = entity_id.split(".")[1]
    state = device_tracker_state(entity_id, lat, lon, accuracy)
    state["attributes"] = {
        "editable": True,
        "id": who,
        "latitude": lat,
        "longitude": lon,
        "gps_accuracy": accuracy,
        "source": f"device_tracker.{who}_iphone",
        "device_trackers": [
            f"device_tracker.{who}_iphone",
            f"device_tracker.{who}_app",
        ],
        "user_id": None,
        "friendly_name": who.title(),
    }
    state["attributes"].update(overrides.pop("attributes", {}))
    state.update(overrides)
    return state


class FakeHomeAssistant:
    """A Home Assistant that serves whatever the test tells it to."""

    def __init__(self):
        self.states = {
            entity: person_state(entity, lat, lon, acc)
            for entity, (lat, lon, acc) in POSITIONS.items()
        }
        self.requests: list[str] = []
        self.fail_with: int | None = None
        self.app = FastAPI()

        @self.app.get("/api/states/{entity_id}")
        async def get_state(entity_id: str, authorization: str = Header(default="")):
            self.requests.append(entity_id)
            if authorization != f"Bearer {TOKEN}":
                # This is exactly what Home Assistant returns for a bad token,
                # and it is the most likely setup mistake.
                raise HTTPException(401, "Unauthorized")
            if self.fail_with:
                raise HTTPException(self.fail_with, "nope")
            if entity_id not in self.states:
                raise HTTPException(404, "Entity not found.")
            return self.states[entity_id]

    def client_factory(self):
        """An httpx client wired straight to the fake app."""
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://ha.test"
        )


@pytest.fixture
def hass(sim_config, monkeypatch):
    """A configured HassSource pointed at a fake Home Assistant."""
    monkeypatch.setenv("HASS_TOKEN", TOKEN)
    sim_config.sources.hass.enabled = True
    sim_config.sources.hass.url = "http://ha.test"
    fake = FakeHomeAssistant()
    fixes: list = []
    rejects: list = []
    source = HassSource(
        sim_config,
        lambda slug, fix: fixes.append((slug, fix)),
        lambda entity, reason: rejects.append((entity, reason)),
        client_factory=fake.client_factory,
    )
    source.fake = fake
    source.fixes_seen = fixes
    source.rejects = rejects
    return source


# -- the happy path ----------------------------------------------------------


async def test_polling_pulls_every_person(hass):
    accepted = await hass.poll_once()
    assert accepted == 6
    assert len(hass.fixes_seen) == 6
    assert {slug for slug, _ in hass.fixes_seen} == {
        "becky", "evan", "elijah", "caleb", "austin", "micah"
    }


async def test_coordinates_and_accuracy_survive_the_round_trip(hass):
    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["austin"].lat == pytest.approx(40.0150)
    assert by_slug["austin"].lon == pytest.approx(-105.2705)
    assert by_slug["austin"].accuracy_m == 10
    assert by_slug["austin"].source == "hass"


async def test_a_person_entity_carries_no_battery_level(hass):
    """The price of preferring a person entity, and it is worth knowing.

    A Home Assistant ``person`` entity aggregates position and nothing else:
    it has no ``battery_level``, because it has no single device to have the
    battery of.  So pointing a hand at ``person.austin`` instead of
    ``device_tracker.austin_iphone`` buys surviving a Find My outage and costs
    the battery reading in the UI.  Written down here rather than discovered
    later when somebody asks why the percentages went away.
    """
    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["austin"].battery is None


async def test_a_device_tracker_does_carry_a_battery_level(hass):
    """...and the other half of that trade, for somebody who wants it."""
    hass.config.people[4].hass_entity = "device_tracker.austin_iphone"
    hass.fake.states["device_tracker.austin_iphone"] = device_tracker_state(
        "device_tracker.austin_iphone", 40.0150, -105.2705, 10
    )
    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["austin"].battery == 82


async def test_the_entity_id_is_carried_for_the_log(hass):
    """And, for a person entity, which tracker is actually driving the hand.

    This is the line that reveals Find My has quietly stopped answering and
    the companion app has been carrying Evan's hand for a fortnight, which is
    otherwise invisible without going and looking in Home Assistant.
    """
    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["evan"].topic == "person.evan via device_tracker.evan_iphone"


async def test_a_bare_tracker_is_logged_as_itself(hass):
    hass.config.people[1].hass_entity = "device_tracker.evan_iphone"
    hass.fake.states["device_tracker.evan_iphone"] = device_tracker_state(
        "device_tracker.evan_iphone", 52.2297, 21.0122, 120
    )
    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["evan"].topic == "device_tracker.evan_iphone"


async def test_the_bearer_token_is_sent(hass):
    await hass.poll_once()
    assert len(hass.fake.requests) == 6
    assert hass.errors == 0


async def test_a_wrong_token_is_reported_not_silently_ignored(hass, monkeypatch):
    """The most likely setup mistake, and it has to be visible in the UI."""
    monkeypatch.setenv("HASS_TOKEN", "wrong")
    accepted = await hass.poll_once()
    assert accepted == 0
    assert hass.errors == 6
    assert "401" in hass.last_error
    assert all("401" in reason for _entity, reason in hass.rejects)


async def test_no_token_means_no_polling_at_all(hass, monkeypatch):
    monkeypatch.delenv("HASS_TOKEN")
    assert await hass.poll_once() == 0
    assert hass.fake.requests == []


# -- the ways Find My actually fails -----------------------------------------


async def test_a_device_with_no_coordinates_is_rejected(hass):
    """Find My reports a device as home/away with no fix when it is offline.

    Turning that into a position at 12 o'clock would be indistinguishable from
    a real sighting at home, which is worse than showing nothing.
    """
    hass.fake.states["person.micah"] = {
        "entity_id": "person.micah",
        "state": "unavailable",
        "attributes": {"source_type": "gps", "friendly_name": "Micah iPhone"},
        "last_updated": datetime.now(UTC).isoformat(),
    }
    accepted = await hass.poll_once()
    assert accepted == 5
    assert any("micah" in entity for entity, _ in hass.rejects)
    assert any("no latitude/longitude" in reason for _e, reason in hass.rejects)


async def test_one_bad_entity_does_not_stop_the_others(hass):
    """A single phone dropping off Find My must not blind the whole clock."""
    del hass.fake.states["person.caleb"]
    accepted = await hass.poll_once()
    assert accepted == 5
    assert hass.errors == 1
    assert "404" in hass.last_error


async def test_home_assistant_being_down_is_survivable(hass):
    hass.fake.fail_with = 503
    assert await hass.poll_once() == 0
    assert hass.errors == 6
    # And it recovers on the next poll with no intervention.
    hass.fake.fail_with = None
    assert await hass.poll_once() == 6


async def test_a_coarse_find_my_fix_is_still_passed_to_the_filter(hass):
    """Find My can report kilometre-scale accuracy; the source hands it on and
    the engine's accuracy filter is what decides, so the two stay separable."""
    hass.fake.states["person.caleb"]["attributes"]["gps_accuracy"] = 5000
    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["caleb"].accuracy_m == 5000


async def test_the_timestamp_comes_from_home_assistant_not_from_now(hass):
    """Staleness has to measure when the phone was seen, not when we polled."""
    old = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    hass.fake.states["person.evan"]["last_updated"] = old.isoformat()
    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["evan"].ts == pytest.approx(old.timestamp(), abs=1)


async def test_only_configured_people_are_polled(sim_config, monkeypatch):
    """A device_tracker nobody is mapped to must not be fetched at all."""
    monkeypatch.setenv("HASS_TOKEN", TOKEN)
    sim_config.sources.hass.enabled = True
    for person in sim_config.people:
        person.hass_entity = None
    sim_config.people[0].hass_entity = "person.becky"
    fake = FakeHomeAssistant()
    source = HassSource(sim_config, lambda s, f: None, client_factory=fake.client_factory)
    await source.poll_once()
    assert fake.requests == ["person.becky"]


# -- end to end through the engine -------------------------------------------


async def test_find_my_positions_drive_the_hands(stack, monkeypatch):
    """The whole route: Home Assistant -> source -> engine -> microsteps."""
    monkeypatch.setenv("HASS_TOKEN", TOKEN)
    stack.config.sources.hass.enabled = True
    stack.config.sources.hass.url = "http://ha.test"
    fake = FakeHomeAssistant()
    source = stack.engine.sources["hass"]
    source.client_factory = fake.client_factory

    await stack.zero_all()
    accepted = await source.poll_once()
    await stack.settle(seconds=8.0)

    assert accepted == 6
    expected = {
        "becky": 0.0, "elijah": 126.8, "caleb": 229.5,
        "austin": 254.8, "micah": 281.9, "evan": 324.5,
    }
    for slug, angle in expected.items():
        state = stack.engine.state(slug)
        assert state.source == "hass", slug
        assert state.target_deg == pytest.approx(angle, abs=0.1), slug
        assert state.actual_deg == pytest.approx(angle, abs=0.6), slug


async def test_a_vague_find_my_fix_is_filtered_before_it_moves_a_hand(stack, monkeypatch):
    """Find My's coarse fixes are exactly what the accuracy limit is for."""
    monkeypatch.setenv("HASS_TOKEN", TOKEN)
    stack.config.sources.hass.enabled = True
    fake = FakeHomeAssistant()
    source = stack.engine.sources["hass"]
    source.client_factory = fake.client_factory

    await stack.zero_all()
    await source.poll_once()
    await stack.settle(seconds=8.0)
    settled = stack.engine.state("austin").target_deg

    # Now Find My loses the plot: a fix on the far side of the world, 9 km wide.
    fake.states["person.austin"]["attributes"].update(
        {"latitude": -31.95, "longitude": 115.86, "gps_accuracy": 9000}
    )
    fake.states["person.austin"]["last_updated"] = datetime.now(
        UTC
    ).isoformat()
    await source.poll_once()
    await asyncio.sleep(0.3)

    assert stack.engine.state("austin").target_deg == pytest.approx(settled)
    assert stack.engine.state("austin").last_reject_reason == "accuracy"


async def test_the_source_can_be_switched_off_from_the_ui(stack, monkeypatch):
    monkeypatch.setenv("HASS_TOKEN", TOKEN)
    stack.config.sources.hass.enabled = True
    fake = FakeHomeAssistant()
    stack.engine.sources["hass"].client_factory = fake.client_factory

    stack.engine.set_source_enabled("hass", False)
    assert not stack.engine.sources["hass"].enabled
    stack.engine.set_source_enabled("hass", True)
    assert stack.engine.sources["hass"].enabled


async def test_describe_shows_what_the_system_page_needs(hass):
    await hass.poll_once()
    described = hass.describe()
    assert described["enabled"] is True
    assert described["token_present"] is True
    assert described["entities"] == 6
    assert described["fixes"] == 6
    assert described["errors"] == 0


# -- the round-robin schedule, end to end ------------------------------------


class RecordingSleep:
    """An ``asyncio.sleep`` that records and advances a fake clock instead."""

    def __init__(self, start):
        self.now = start
        self.waits: list[float] = []

    async def __call__(self, seconds):
        self.waits.append(seconds)
        self.now = self.now + __import__("datetime").timedelta(seconds=seconds)
        # Yield so the task can be cancelled between polls.
        await asyncio.sleep(0)


async def _run_round_robin(hass, start, polls):
    """Drive the source's own loop for a number of polls, then stop it."""
    sleeper = RecordingSleep(start)
    hass._sleep = sleeper
    hass.schedule._clock = lambda: sleeper.now
    task = asyncio.create_task(hass._loop_round_robin())
    for _ in range(2000):
        await asyncio.sleep(0)
        if len(hass.fake.requests) >= polls:
            break
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return sleeper


@pytest.fixture
def scheduled(hass):
    """The same fake Home Assistant, with the round-robin schedule on."""
    settings = hass.config.sources.hass.schedule
    settings.enabled = True
    settings.day_start = "07:00"
    settings.day_end = "22:00"
    settings.timezone = "America/Chicago"
    settings.day_cycle_s = 1800.0
    settings.night_cycle_s = 3600.0
    hass.schedule = hass._build_schedule()
    return hass


async def test_each_person_is_polled_once_per_pass_and_in_turn(scheduled):
    """Six people, one at a time, nobody skipped and nobody polled twice."""
    start = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    await _run_round_robin(scheduled, start, polls=6)
    polled = scheduled.fake.requests[:6]
    assert sorted(polled) == sorted(scheduled.entities)
    assert len(set(polled)) == 6


async def test_the_gap_is_five_minutes_during_the_day(scheduled):
    # Noon UTC on 30 November is 06:00 Chicago -- before the window opens --
    # so use a time that is unambiguously daytime there.
    start = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)  # 12:00 Chicago
    sleeper = await _run_round_robin(scheduled, start, polls=6)
    assert sleeper.waits[:6] == [300.0] * 6


async def test_the_gap_is_ten_minutes_at_night(scheduled):
    start = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)  # 03:00 Chicago
    sleeper = await _run_round_robin(scheduled, start, polls=6)
    assert sleeper.waits[:6] == [600.0] * 6


async def test_the_gap_stretches_when_the_window_closes_mid_pass(scheduled):
    """Crossing into the evening slows the *next* gap, not the next pass.

    Starting at 21:50 Chicago, the first gap is still five minutes; by the
    second the window has closed and it should be ten. Nobody is skipped at
    the boundary.
    """
    start = datetime(2026, 12, 1, 3, 50, tzinfo=UTC)  # 21:50 Chicago
    sleeper = await _run_round_robin(scheduled, start, polls=4)
    assert sleeper.waits[0] == 300.0
    assert 600.0 in sleeper.waits[1:4]
    assert len(set(scheduled.fake.requests[:4])) == 4


async def test_no_two_hands_are_ever_commanded_in_the_same_instant(scheduled):
    """The reason for all of this: one hand starts moving at a time.

    Six steppers accelerating together is the worst case the power supply
    sees, and a brown-out mid-move loses steps silently on an open-loop hand.
    """
    start = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
    moments: list[float] = []
    sleeper = RecordingSleep(start)
    original = scheduled.on_fix

    def record(slug, fix):
        moments.append(sleeper.now.timestamp())
        return original(slug, fix)

    scheduled.on_fix = record
    scheduled._sleep = sleeper
    scheduled.schedule._clock = lambda: sleeper.now
    task = asyncio.create_task(scheduled._loop_round_robin())
    for _ in range(2000):
        await asyncio.sleep(0)
        if len(moments) >= 6:
            break
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert len(moments) == 6
    assert len(set(moments)) == 6, "two hands were commanded at the same instant"


async def test_nobody_configured_does_not_spin(scheduled):
    for person in scheduled.config.people:
        person.hass_entity = None
    start = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
    sleeper = RecordingSleep(start)
    scheduled._sleep = sleeper
    scheduled.schedule._clock = lambda: sleeper.now
    task = asyncio.create_task(scheduled._loop_round_robin())
    for _ in range(50):
        await asyncio.sleep(0)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert scheduled.fake.requests == []
    # It idles a whole cycle rather than looping flat out -- and the idle
    # wait respects day and night too, so once the fake clock has run on
    # past 22:00 the gaps become the night cycle.
    assert sleeper.waits
    assert all(w in (1800.0, 3600.0) for w in sleeper.waits)
    assert min(sleeper.waits) >= 1800.0


async def test_one_entity_failing_does_not_stop_the_rotation(scheduled):
    del scheduled.fake.states["person.caleb"]
    start = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
    await _run_round_robin(scheduled, start, polls=6)
    # All six were attempted; the missing one was counted as an error.
    assert len(set(scheduled.fake.requests[:6])) == 6
    assert scheduled.errors >= 1


async def test_with_the_schedule_off_everybody_is_polled_together(hass):
    assert hass.schedule is None
    await hass.poll_once()
    assert len(hass.fake.requests) == 6


async def test_describe_tells_the_system_page_what_it_is_doing(scheduled):
    shape = scheduled.describe()["schedule"]
    assert shape["enabled"] is True
    assert shape["people"] == 6
    assert shape["window"] == "07:00-22:00"
    assert shape["cycle_s"] in (1800.0, 3600.0)


# -- the zone name reaching the little screen --------------------------------


async def test_a_home_assistant_zone_becomes_the_place_on_the_fix(hass):
    """A person entity's *state* is its zone, and that is the place name.

    No reverse geocoding, no third-party lookup, and nobody's position
    leaves the house: the zones were already drawn in Home Assistant by
    whoever set it up.
    """
    hass.fake.states["person.evan"]["state"] = "School"
    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["evan"].place == "School"


async def test_not_home_is_carried_but_is_not_a_place(hass):
    # The parser passes the state through as-is; deciding it is not a place
    # happens in one spot, clean_place, rather than being spread about.
    from clockd.state import clean_place

    await hass.poll_once()
    by_slug = dict(hass.fixes_seen)
    assert by_slug["evan"].place == "not_home"
    assert clean_place(by_slug["evan"].place) is None


async def test_the_zone_reaches_the_display_topic(stack):
    """End to end: a zone in Home Assistant, words on the ESP32's screen.

    This is the whole point of the feature, and the display topic is the
    only thing the nodes read, so it is the thing worth asserting.
    """
    from clockd.state import Fix

    engine = stack.engine
    slug = next(iter(engine.people))
    state = engine.people[slug]
    await engine.on_fix(
        slug,
        Fix(lat=44.9537, lon=-93.0900, source="hass", place="School"),
    )
    await asyncio.sleep(0.05)
    payload = stack.retained(f"clock/display/{slug}")
    assert payload is not None
    assert payload["text"] == "School"
    assert payload["place"] == "School"
    # And the hand is still driven by distance, not by the words.
    assert state.target_deg is not None
