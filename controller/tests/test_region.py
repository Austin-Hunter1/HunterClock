"""Naming where somebody is: Minnesota city, US state, or country."""

from __future__ import annotations

import time

import pytest

from clockd import region
from clockd.region import region_name
from clockd.state import Fix, Override, PersonState

STALE_AFTER = 6 * 3600.0


@pytest.mark.parametrize(
    "lat,lon,expected",
    [
        # Minnesota says the city, and the state where there is no city
        (44.9770, -93.2650, "Minneapolis"),
        (44.9537, -93.0900, "St. Paul"),
        (46.7870, -92.1000, "Duluth"),
        (48.0000, -91.3000, "Minnesota"),
        (47.2000, -91.0000, "Minnesota"),  # out on Lake Superior
        # just over the state line from a Minnesota city
        (46.8740, -96.7670, "Moorhead"),
        (46.8770, -96.7900, "North Dakota"),
        (44.9750, -92.7570, "Wisconsin"),
        # other states and territories
        (40.0150, -105.2705, "Colorado"),
        (44.5646, -123.2620, "Oregon"),
        (38.8900, -77.0300, "Washington, DC"),
        (21.3070, -157.8580, "Hawaii"),
        (52.9000, 172.9000, "Alaska"),  # the far side of the date line
        (18.4600, -66.1000, "Puerto Rico"),
        # water inside and beside the US
        (43.5000, -87.0000, "Michigan"),
        (37.8200, -122.4000, "California"),
        # border cities, where the coarse country map alone gets it wrong
        (48.6120, -93.4000, "Canada"),
        (42.3140, -83.0360, "Canada"),
        (42.3300, -83.0450, "Michigan"),
        (31.7300, -106.4800, "Mexico"),
        (31.7600, -106.4870, "Texas"),
        # abroad
        (52.2297, 21.0122, "Poland"),
        (51.5000, -0.1200, "United Kingdom"),
        (-29.5000, 28.0000, "Lesotho"),  # a hole in South Africa
        (45.4370, 12.3350, "Italy"),  # Venice, off the coarse coast
        (-33.8600, 151.2100, "Australia"),
        # two Georgias
        (33.7500, -84.3900, "Georgia"),
        (41.7000, 44.8000, "Georgia (country)"),
        # nowhere to name
        (40.0000, -40.0000, None),
        (90.0000, 0.0000, None),
        (None, None, None),
    ],
)
def test_places(lat, lon, expected):
    assert region_name(lat, lon) == expected


def test_every_label_is_ascii_and_used():
    states = {area.name for area in region._states()}
    countries = {area.name for area in region._countries()}
    cities = {area.name for area in region._cities()}
    # A label for a name the maps do not have is a typing mistake.
    assert set(region._LABELS) <= states | countries | cities
    assert set(region._COUNTRY_LABELS) <= countries
    shown = [region._LABELS.get(name, name) for name in states | countries | cities]
    assert [name for name in shown if not name.isascii()] == []


def test_a_broken_map_falls_back_to_the_distance(monkeypatch):
    def broken():
        raise FileNotFoundError("us-states-10m.json")

    region._cached.cache_clear()
    monkeypatch.setattr(region, "_states", broken)
    assert region_name(40.0, -105.0) is None
    region._cached.cache_clear()


def person(lat: float, lon: float, distance_km: float, fix_km: float | None = None) -> PersonState:
    now = time.time()
    state = PersonState(name="Evan", slug="evan", level=2, channel=1)
    state.last_fix = Fix(lat=lat, lon=lon, source="hass", ts=now, received=now, distance_km=fix_km)
    state.last_seen = now
    state.distance_km = distance_km
    return state


def test_the_screen_says_the_region_and_keeps_the_rest_of_the_message():
    payload = person(40.015, -105.2705, 1120.0).to_display_payload(STALE_AFTER)
    assert payload["text"] == "Colorado"
    # "place" stays what the source called it, so nothing else changes meaning.
    assert payload["place"] is None
    assert payload["distance_km"] == 1120.0


def test_a_zone_still_beats_the_region():
    state = person(44.9770, -93.2650, 19.0)
    state.place = "School"
    assert state.display_text(STALE_AFTER) == "School"


def test_home_is_still_home_and_its_own_city_is_named_beyond_it():
    assert person(44.9109, -93.5017, 0.0).display_text(STALE_AFTER) == "HOME"
    assert person(44.9250, -93.4687, 3.0).display_text(STALE_AFTER) == "Minnetonka"


def test_a_stale_person_keeps_the_region():
    state = person(52.2297, 21.0122, 7537.0)
    state.last_seen -= STALE_AFTER + 60
    assert state.display_text(STALE_AFTER) == "Poland"


def test_a_pretend_location_is_named_and_a_pretend_distance_is_not():
    state = person(52.2297, 21.0122, 500.0)
    until = time.time() + 60
    state.override = Override(expires_at=until, lat=48.86, lon=2.35)
    assert state.display_text(STALE_AFTER) == "France"
    state.override = Override(expires_at=until, distance_km=500.0)
    assert state.display_text(STALE_AFTER) == "500 km away"


def test_a_distance_only_report_is_not_named_after_home():
    state = person(44.9109, -93.5017, 340.0, fix_km=340.0)
    assert state.display_text(STALE_AFTER) == "340 km away"
