"""The Home Assistant source's "gone quiet" warning and its "Check now" refresh.

Found the hard way on the real clock: Apple expired Home Assistant's iCloud
sign-in, HA kept calling the integration "loaded", and for two days the only
sign was that nothing changed. These tests drive HassSource against a fake
Home Assistant so neither behaviour depends on a network.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from clockd.config import example_config_path, load_config
from clockd.sources.hass import HassSource


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


class Response:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


class FakeHA:
    """Answers the three URLs the source uses, and records what it was asked."""

    def __init__(self, *, tracker_age_s: float = 60.0, service_status: int = 200):
        self.tracker_age_s = tracker_age_s
        self.service_status = service_status
        self.posts: list[str] = []
        self.gets: list[str] = []

    def factory(self):
        return Client(self)

    def person(self, entity: str) -> dict:
        now = time.time()
        return {
            "entity_id": entity,
            "state": "home",
            "last_updated": iso(now - 30),
            "attributes": {"latitude": 44.93, "longitude": -93.49, "gps_accuracy": 5},
        }

    def states(self) -> list[dict]:
        now = time.time()
        return [
            {"entity_id": "device_tracker.a", "last_updated": iso(now - self.tracker_age_s - 500)},
            {"entity_id": "device_tracker.b", "last_updated": iso(now - self.tracker_age_s)},
            # Not a tracker: must not count, however fresh.
            {"entity_id": "sun.sun", "last_updated": iso(now)},
        ]


class Client:
    def __init__(self, ha: FakeHA):
        self.ha = ha

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, headers=None):
        self.ha.gets.append(url)
        if url.endswith("/api/states"):
            return Response(200, self.ha.states())
        return Response(200, self.ha.person(url.rsplit("/", 1)[1]))

    async def post(self, url, headers=None, json=None):
        self.ha.posts.append(url)
        return Response(self.ha.service_status, [])


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv("HASS_TOKEN", "test-token")
    cfg = load_config(example_config_path())
    cfg.sources.hass.enabled = True
    cfg.sources.hass.url = "http://ha.test:8123"
    return cfg


def source(config, ha: FakeHA, fixes: list | None = None) -> HassSource:
    sink = fixes if fixes is not None else []
    return HassSource(config, lambda slug, fix: sink.append(slug), client_factory=ha.factory)


# -- gone quiet ----------------------------------------------------------------


async def test_fresh_trackers_are_not_quiet(config):
    src = source(config, FakeHA(tracker_age_s=60))
    await src.poll_once()
    assert src.trackers_seen == 2
    assert 55 <= src.quiet_s() <= 120
    assert src.is_quiet() is False
    assert src.describe()["quiet"] is False


async def test_trackers_frozen_for_hours_are_quiet(config):
    # The real failure: every tracker frozen for ~44 h while persons still
    # answered 200 with their old position.
    src = source(config, FakeHA(tracker_age_s=44 * 3600))
    await src.poll_once()
    assert src.is_quiet() is True
    described = src.describe()
    assert described["quiet"] is True
    assert described["quiet_s"] > config.sources.hass.quiet_after_s


async def test_the_newest_tracker_counts_not_the_oldest(config):
    # One forgotten iPad that never updates must not raise the alarm.
    src = source(config, FakeHA(tracker_age_s=120))
    await src.poll_once()
    assert src.quiet_s() < 600


async def test_unknown_until_the_first_poll(config):
    src = source(config, FakeHA())
    assert src.quiet_s() is None
    assert src.is_quiet() is False


async def test_a_disabled_source_is_never_quiet(config):
    src = source(config, FakeHA(tracker_age_s=99 * 3600))
    await src.poll_once()
    config.sources.hass.enabled = False
    assert src.is_quiet() is False


# -- check now -----------------------------------------------------------------


async def test_check_now_asks_icloud_then_reads_everyone_back(config):
    ha = FakeHA()
    fixes: list[str] = []
    waited: list[float] = []

    async def no_sleep(seconds):
        waited.append(seconds)

    src = source(config, ha, fixes)
    result = await src.refresh_now(sleep=no_sleep)

    assert ha.posts == ["http://ha.test:8123/api/services/icloud/update"]
    assert waited == [config.sources.hass.refresh_wait_s]
    assert result["ok"] is True
    assert result["positions"] == 6
    assert sorted(fixes) == sorted(p.slug for p in config.people)
    assert src.describe()["last_refresh"]["ok"] is True


async def test_check_now_reports_home_assistant_refusing(config):
    ha = FakeHA(service_status=400)
    src = source(config, ha)

    async def no_sleep(_):
        raise AssertionError("must not wait after a refusal")

    result = await src.refresh_now(sleep=no_sleep)
    assert result["ok"] is False
    assert "400" in result["error"] and "iCloud" in result["error"]
    assert not any(url.endswith("/api/states/person.becky") for url in ha.gets)


async def test_check_now_needs_the_token(config, monkeypatch):
    monkeypatch.delenv("HASS_TOKEN")
    ha = FakeHA()
    result = await source(config, ha).refresh_now(sleep=lambda _: None)
    assert result["ok"] is False and "HASS_TOKEN" in result["error"]
    assert ha.posts == []


async def test_check_now_with_the_source_off(config):
    config.sources.hass.enabled = False
    ha = FakeHA()
    result = await source(config, ha).refresh_now(sleep=lambda _: None)
    assert result["ok"] is False
    assert ha.posts == []
