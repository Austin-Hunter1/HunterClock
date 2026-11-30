"""Home Assistant REST source (optional, P2, lowest priority).

Polls ``GET /api/states/<entity_id>`` with a long-lived access token and reads
the ``latitude``/``longitude`` attributes.  This is the route an iPhone's
location takes to the clock, because **Apple has no public Find My API**: Home
Assistant's iCloud integration does the talking to Apple and leaves a clean
entity for us to read.  See ``docs/RUNBOOK.md`` section 2.2.

The token comes from the environment (``HASS_TOKEN`` by default) and is never
written to the config file or the logs.  ``docs/hardware-plan.html`` notes that
Home Assistant's iCloud/Find My integration is flaky -- Apple rate-limits it and
2FA re-prompts break it every few weeks -- which is exactly why this is the
lowest-priority source and OwnTracks is the one to trust.

**Point ``hass_entity`` at a ``person.`` entity, not a ``device_tracker.``.**
Both work here and carry the same ``latitude``/``longitude`` attributes, but a
person entity is Home Assistant's own aggregate of everything that knows where
somebody is, and it picks whichever is currently reporting.  That matters for
the failure this source is known for: when iCloud stops answering, a person
entity backed by both Find My and the Home Assistant companion app keeps
producing fixes, where a hand pointed straight at ``device_tracker.x_iphone``
simply goes stale.  A person entity also names its current tracker in a
``source`` attribute, which is recorded on the fix so the Logs page can say
which one a hand is actually following today.

A ``device_tracker`` with ``source_type: gps`` reports ``gps_accuracy`` in
metres; one tracking by router or by geofence reports no coordinates at all,
only ``home``/``not_home``, and those are reported as an error rather than
silently turned into a position at home -- a hand pointing at 12 because Home
Assistant said "home" would be indistinguishable from a real fix.  A person
entity whose only tracker is router-based behaves the same way.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from ..config import ClockConfig
from ..state import Fix
from .common import ParseResult, number
from .schedule import PollSchedule, parse_hhmm

log = logging.getLogger(__name__)

FixCallback = Callable[[str, Fix], Awaitable[None] | None]


def parse_hass_state(
    data: Any, config: ClockConfig, entity_id: str, *, now: float | None = None
) -> ParseResult:
    """Turn a Home Assistant state object into a fix.

    Args:
        data: The decoded JSON from ``/api/states/<entity>``.
        config: Used to find which person owns the entity.
        entity_id: The entity that was polled.
        now: Current unix time.

    Returns:
        A :class:`ParseResult`.
    """
    now = now if now is not None else time.time()

    person = None
    for candidate in config.people:
        if candidate.hass_entity and candidate.hass_entity.lower() == entity_id.lower():
            person = candidate
            break
    if person is None:
        return ParseResult(error=f"no person owns Home Assistant entity {entity_id!r}")

    if not isinstance(data, dict):
        return ParseResult(person=person, error=f"state for {entity_id} is not an object")

    attributes = data.get("attributes")
    if not isinstance(attributes, dict):
        attributes = {}

    lat = number(attributes.get("latitude"))
    lon = number(attributes.get("longitude"))
    if lat is None or lon is None:
        return ParseResult(
            person=person,
            error="{} has no latitude/longitude attributes (state {!r}); a router- or "
            "geofence-based tracker cannot drive a hand".format(entity_id, data.get("state")),
        )

    timestamp = now
    updated = data.get("last_updated") or data.get("last_changed")
    if isinstance(updated, str):
        parsed = _parse_iso(updated)
        if parsed is not None:
            timestamp = parsed

    # A person entity names the tracker it is currently following. Recording
    # it means the Logs page can show that Austin's hand is being driven by
    # the companion app today because Find My stopped answering last Tuesday,
    # which is otherwise invisible until somebody goes looking in Home
    # Assistant itself.
    via = attributes.get("source")
    origin = f"{entity_id} via {via}" if isinstance(via, str) and via else entity_id

    return ParseResult(
        person=person,
        fix=Fix(
            lat=lat,
            lon=lon,
            source="hass",
            ts=timestamp,
            received=now,
            accuracy_m=number(attributes.get("gps_accuracy")),
            battery=number(attributes.get("battery_level")),
            topic=origin,
        ),
    )


def _parse_iso(text: str) -> float | None:
    """Parse a Home Assistant ISO timestamp into unix seconds."""
    from datetime import datetime

    cleaned = text.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(cleaned).timestamp()
    except ValueError:
        return None


class HassSource:
    """Polls Home Assistant for each person who has an entity configured."""

    name = "hass"

    def __init__(
        self,
        config: ClockConfig,
        on_fix: FixCallback,
        on_reject: Callable[[str, str], None] | None = None,
        *,
        client_factory: Callable[[], Any] | None = None,
        sleep=None,
        clock=None,
    ):
        self.config = config
        self.on_fix = on_fix
        self.on_reject = on_reject
        self.client_factory = client_factory
        self.polls = 0
        self.fixes = 0
        self.errors = 0
        self.last_error: str | None = None
        self.last_polled: str | None = None
        self._task: asyncio.Task | None = None
        # Injected so a test can put a day of polling through the loop
        # without waiting for one.
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self.schedule = self._build_schedule(clock)

    def _build_schedule(self, clock=None):
        """A :class:`PollSchedule`, or ``None`` when it is switched off."""
        settings = self.config.sources.hass.schedule
        if not settings.enabled:
            return None
        return PollSchedule(
            day_cycle_s=settings.day_cycle_s,
            night_cycle_s=settings.night_cycle_s,
            day_start=parse_hhmm(settings.day_start),
            day_end=parse_hhmm(settings.day_end),
            timezone=settings.timezone,
            clock=clock,
        )

    @property
    def enabled(self) -> bool:
        """Whether this source is switched on in config."""
        return self.config.sources.hass.enabled

    @property
    def entities(self) -> list[str]:
        """The entity ids to poll."""
        return [p.hass_entity for p in self.config.people if p.hass_entity]

    def token(self) -> str | None:
        """The long-lived token, from the environment only."""
        return os.environ.get(self.config.sources.hass.token_env) or None

    async def start(self, bus=None) -> None:
        """Start the polling task, if enabled and a token is present."""
        if not self.enabled:
            log.info("hass source disabled")
            return
        if not self.token():
            self.last_error = f"{self.config.sources.hass.token_env} is not set in the environment"
            log.warning("hass source enabled but %s", self.last_error)
            return
        if self.schedule is not None:
            shape = self.schedule.describe(len(self.entities))
            log.info(
                "hass source polling round robin: %d people, %s now (%s), "
                "one every %.0fs, a full pass every %.0fs",
                shape["people"],
                "daytime" if shape["daytime"] else "night",
                shape["local_time"],
                shape["step_s"],
                shape["cycle_s"],
            )
        else:
            log.info(
                "hass source polling every %.0fs, all %d together",
                self.config.sources.hass.poll_interval_s,
                len(self.entities),
            )
        self._task = asyncio.create_task(self._loop(), name="hass-poll")

    async def stop(self) -> None:
        """Cancel the polling task."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        """Poll forever, either everybody at once or one person at a time."""
        if self.schedule is None:
            await self._loop_together()
        else:
            await self._loop_round_robin()

    async def _loop_together(self) -> None:
        """Every person, on one fixed interval.  The original behaviour."""
        interval = self.config.sources.hass.poll_interval_s
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - network trouble
                self.errors += 1
                self.last_error = str(exc)
                log.warning("Home Assistant poll failed: %s", exc)
            await self._sleep(interval)

    async def _loop_round_robin(self) -> None:
        """One person at a time, spaced so a full pass takes one cycle.

        The gap is recomputed before every sleep rather than once per pass,
        so crossing into the evening stretches the *next* gap instead of
        taking effect a cycle late.  Which person is next survives that
        change, so nobody is skipped or polled twice at the boundary.
        """
        index = 0
        while True:
            entities = self.entities
            count = len(entities)
            if count == 0:
                # Nobody configured yet. Idle at the cycle length rather than
                # spinning; a config reload can add people underneath us.
                await self._sleep(self.schedule.cycle_s())
                continue

            index %= count
            entity = entities[index]
            index += 1

            try:
                await self.poll_entity(entity)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - network trouble
                self.errors += 1
                self.last_error = str(exc)
                log.warning("Home Assistant poll of %s failed: %s", entity, exc)

            await self._sleep(self.schedule.step_s(count))

    async def poll_once(self) -> int:
        """Poll every configured entity once, on one connection.

        Returns:
            How many fixes were accepted.
        """
        entities = self.entities
        if not entities or not self.token():
            return 0
        async with self._client() as client:
            accepted = 0
            for entity in entities:
                accepted += await self._fetch(client, entity)
        return accepted

    async def poll_entity(self, entity: str) -> int:
        """Poll a single entity.

        Used by the round-robin schedule, which wants one person at a time so
        that no two hands are ever commanded in the same instant.

        Returns:
            1 if a fix was accepted, 0 otherwise.
        """
        if not self.token():
            return 0
        async with self._client() as client:
            return await self._fetch(client, entity)

    def _client(self):
        """An HTTP client, or whatever a test injected in its place."""
        import httpx

        factory = self.client_factory
        if factory is not None:
            return factory()
        return httpx.AsyncClient(
            timeout=10.0, verify=self.config.sources.hass.verify_tls
        )

    async def _fetch(self, client, entity: str) -> int:
        """Read one entity and hand on whatever came of it.

        Every failure is counted, recorded as ``last_error`` and reported to
        ``on_reject`` so the Logs page can say why a particular hand has gone
        quiet.  One entity failing never stops the others: a phone that has
        dropped off Find My must not blind the whole clock.
        """
        settings = self.config.sources.hass
        token = self.token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self.polls += 1
        url = "{}/api/states/{}".format(settings.url.rstrip("/"), entity)
        try:
            response = await client.get(url, headers=headers)
        except Exception as exc:
            self.errors += 1
            self.last_error = f"{entity}: {exc}"
            self._reject(entity, str(exc))
            return 0
        if response.status_code != 200:
            self.errors += 1
            message = f"HTTP {response.status_code}"
            self.last_error = f"{entity}: {message}"
            self._reject(entity, message)
            return 0
        result = parse_hass_state(response.json(), self.config, entity)
        if result.error is not None:
            self.errors += 1
            self.last_error = result.error
            self._reject(entity, result.error)
            return 0
        if result.fix is None or result.person is None:
            return 0
        self.fixes += 1
        self.last_polled = entity
        outcome = self.on_fix(result.person.slug, result.fix)
        if outcome is not None:
            await outcome
        return 1

    def _reject(self, entity: str, reason: str) -> None:
        if self.on_reject is not None:
            self.on_reject(entity, reason)

    def describe(self) -> dict:
        """Counters for the UI."""
        info = {
            "name": self.name,
            "enabled": self.enabled,
            "url": self.config.sources.hass.url,
            "entities": len(self.entities),
            "token_present": bool(self.token()),
            "polls": self.polls,
            "fixes": self.fixes,
            "errors": self.errors,
            "last_error": self.last_error,
            "last_polled": self.last_polled,
        }
        if self.schedule is None:
            info["schedule"] = {
                "enabled": False,
                "interval_s": self.config.sources.hass.poll_interval_s,
            }
        else:
            info["schedule"] = {"enabled": True, **self.schedule.describe(len(self.entities))}
        return info
