"""A name for where somebody is: a Minnesota city, a US state, or a country.

This is the line on a little screen when a person is away from home and not in
a zone anybody has named. Everything is worked out here, from map files that
ship with the clock. Nobody's position is sent anywhere to be looked up.

* Minnesota's city limits: ``data/mn-cities.json`` (``tools/make_mn_cities.py``).
* US states and the world's countries: the Globe page's own map files.

The country map is a coarse one, out by a few kilometres in places, and the
state map stops at the shore. So states are looked up first, and a point that
is on no state is given to whichever state or country is nearest.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_LOG = logging.getLogger(__name__)

_HERE = Path(__file__).resolve().parent
_MAPS = _HERE / "web" / "static" / "vendor"

#: How far off a coast still counts as being there. Past this, somebody is at
#: sea or in the air, and a distance says more than a country does.
NEAR_SHORE_KM = 25.0

_KM_PER_DEG = 111.2
_USA = "United States of America"
_DETAILED_STATE = "Minnesota"

#: Map names that are abbreviated, out of date, too long for a round screen, or
#: that would read as somewhere else. Anything not here is shown as it is.
_LABELS = {
    # The one Minnesota city too long for the screens' small font
    "Norwood Young America": "Norwood",
    # States and territories
    "Commonwealth of the Northern Mariana Islands": "Northern Marianas",
    "District of Columbia": "Washington, DC",
    "United States Virgin Islands": "US Virgin Islands",
    # Countries and the rest
    "Antigua and Barb.": "Antigua & Barbuda",
    "Ashmore and Cartier Is.": "Australia",
    "Bosnia and Herz.": "Bosnia",
    "Br. Indian Ocean Ter.": "Chagos Islands",
    "British Virgin Is.": "British Virgin Isl.",
    "Cabo Verde": "Cape Verde",
    "Cayman Is.": "Cayman Islands",
    "Congo": "Congo Republic",
    "Cook Is.": "Cook Islands",
    "Curaçao": "Curacao",
    "Côte d'Ivoire": "Ivory Coast",
    "Dem. Rep. Congo": "DR Congo",
    "Dominican Rep.": "Dominican Republic",
    "Eq. Guinea": "Equatorial Guinea",
    "Faeroe Is.": "Faroe Islands",
    "Falkland Is.": "Falkland Islands",
    "Fr. Polynesia": "French Polynesia",
    "Fr. S. Antarctic Lands": "French Antarctic",
    "Heard I. and McDonald Is.": "Heard Island",
    "Indian Ocean Ter.": "Christmas Island",
    "Macedonia": "North Macedonia",
    "Marshall Is.": "Marshall Islands",
    "N. Cyprus": "Northern Cyprus",
    "N. Mariana Is.": "Northern Marianas",
    "Pitcairn Is.": "Pitcairn Islands",
    "S. Geo. and the Is.": "South Georgia",
    "S. Sudan": "South Sudan",
    "Solomon Is.": "Solomon Islands",
    "St-Barthélemy": "St Barthelemy",
    "St-Martin": "St Martin",
    "St. Kitts and Nevis": "St Kitts & Nevis",
    "St. Pierre and Miquelon": "St Pierre",
    "St. Vin. and Gren.": "St Vincent",
    "São Tomé and Principe": "Sao Tome",
    "Trinidad and Tobago": "Trinidad & Tobago",
    "Turks and Caicos Is.": "Turks & Caicos",
    "U.S. Virgin Is.": "US Virgin Islands",
    "United Arab Emirates": "UAE",
    "W. Sahara": "Western Sahara",
    "Wallis and Futuna Is.": "Wallis & Futuna",
    "eSwatini": "Eswatini",
    "Åland": "Aland Islands",
}

#: The state keeps the plain name; the country is the one that needs telling apart.
_COUNTRY_LABELS = {"Georgia": "Georgia (country)"}


@dataclass(frozen=True)
class _Ring:
    """One closed outline, with its bounds so most can be skipped at a glance."""

    lons: tuple[float, ...]
    lats: tuple[float, ...]
    west: float
    east: float
    south: float
    north: float


@dataclass(frozen=True)
class _Area:
    """A named place: its outlines and the holes in them."""

    name: str
    rings: tuple[_Ring, ...]

    def contains(self, lat: float, lon: float) -> bool:
        """Even-odd rule over every ring, which takes care of holes and islands."""
        inside = False
        for ring in self.rings:
            if not (ring.south <= lat <= ring.north and lon <= ring.east):
                continue
            lons, lats = ring.lons, ring.lats
            for i in range(len(lats) - 1):
                south = lats[i] > lat
                if south != (lats[i + 1] > lat):
                    along = (lat - lats[i]) / (lats[i + 1] - lats[i])
                    if lon < lons[i] + along * (lons[i + 1] - lons[i]):
                        inside = not inside
        return inside

    def distance_km(self, lat: float, lon: float, limit: float) -> float:
        """Distance to the outline, or infinity when it is not within ``limit``.

        Flat-earth arithmetic around the point, which is plenty for asking
        which of two shores is nearer.
        """
        per_lon = _KM_PER_DEG * max(math.cos(math.radians(lat)), 0.01)
        best = limit
        found = False
        for ring in self.rings:
            dx = max(ring.west - lon, lon - ring.east, 0.0) * per_lon
            dy = max(ring.south - lat, lat - ring.north, 0.0) * _KM_PER_DEG
            if math.hypot(dx, dy) > best:
                continue
            xs = [(value - lon) * per_lon for value in ring.lons]
            ys = [(value - lat) * _KM_PER_DEG for value in ring.lats]
            for i in range(len(xs) - 1):
                ex, ey = xs[i + 1] - xs[i], ys[i + 1] - ys[i]
                length = ex * ex + ey * ey
                t = -(xs[i] * ex + ys[i] * ey) / length if length else 0.0
                t = min(max(t, 0.0), 1.0)
                gap = math.hypot(xs[i] + t * ex, ys[i] + t * ey)
                if gap <= best:
                    best, found = gap, True
        return best if found else math.inf


def _ring(points: Iterable[tuple[float, float]]) -> _Ring:
    lons, lats = zip(*points, strict=True)
    return _Ring(lons, lats, min(lons), max(lons), min(lats), max(lats))


def _topojson(path: Path, layer: str) -> tuple[_Area, ...]:
    """The named areas in one layer of a TopoJSON file."""
    topology = json.loads(path.read_text(encoding="utf-8"))
    (sx, sy), (tx, ty) = topology["transform"]["scale"], topology["transform"]["translate"]
    arcs = []
    for arc in topology["arcs"]:
        x = y = 0
        points = []
        for dx, dy in arc:
            x, y = x + dx, y + dy
            points.append((x * sx + tx, y * sy + ty))
        arcs.append(points)

    def outline(indexes: list[int]) -> _Ring:
        points: list[tuple[float, float]] = []
        for index in indexes:
            # A negative index is the same border walked the other way.
            arc = arcs[index] if index >= 0 else arcs[~index][::-1]
            points += arc[1:] if points else arc
        return _ring(points)

    areas = []
    for shape in topology["objects"][layer]["geometries"]:
        if shape["type"] == "Polygon":
            polygons = [shape["arcs"]]
        elif shape["type"] == "MultiPolygon":
            polygons = shape["arcs"]
        else:
            continue
        rings = tuple(outline(ring) for polygon in polygons for ring in polygon)
        areas.append(_Area(shape["properties"]["name"], rings))
    return tuple(areas)


@lru_cache(maxsize=1)
def _states() -> tuple[_Area, ...]:
    return _topojson(_MAPS / "us-states-10m.json", "states")


@lru_cache(maxsize=1)
def _countries() -> tuple[_Area, ...]:
    return _topojson(_MAPS / "world-50m.json", "countries")


@lru_cache(maxsize=1)
def _cities() -> tuple[_Area, ...]:
    data = json.loads((_HERE / "data" / "mn-cities.json").read_text(encoding="utf-8"))
    scale = data["scale"]
    areas = []
    for name, rings in data["cities"]:
        outlines = []
        for flat in rings:
            x = y = 0
            points = []
            for dx, dy in zip(flat[::2], flat[1::2], strict=True):
                x, y = x + dx, y + dy
                points.append((x / scale, y / scale))
            outlines.append(_ring(points))
        areas.append(_Area(name, tuple(outlines)))
    return tuple(areas)


def _containing(areas: tuple[_Area, ...], lat: float, lon: float) -> str | None:
    return next((area.name for area in areas if area.contains(lat, lon)), None)


def _nearest(
    areas: Iterable[_Area], lat: float, lon: float, limit: float
) -> tuple[float, str | None]:
    best, name = limit, None
    for area in areas:
        gap = area.distance_km(lat, lon, best)
        if gap < best:
            best, name = gap, area.name
    return best, name


def _in_state(name: str, lat: float, lon: float) -> str:
    if name == _DETAILED_STATE:
        # Outside every city limit is a township or open country: say the state.
        name = _containing(_cities(), lat, lon) or name
    return _LABELS.get(name, name)


def _in_country(name: str) -> str:
    return _COUNTRY_LABELS.get(name) or _LABELS.get(name, name)


def _look_up(lat: float, lon: float) -> str | None:
    state = _containing(_states(), lat, lon)
    if state:
        return _in_state(state, lat, lon)
    country = _containing(_countries(), lat, lon)
    if country and country != _USA:
        return _in_country(country)
    # On the water, or in the sliver where the two maps disagree. A point the
    # country map puts in the US may be mid-lake, so that has no limit.
    limit = math.inf if country else NEAR_SHORE_KM
    gap, state = _nearest(_states(), lat, lon, limit)
    others = (area for area in _countries() if area.name != _USA)
    _, country = _nearest(others, lat, lon, gap)
    if country:
        return _in_country(country)
    return _in_state(state, lat, lon) if state else None


@lru_cache(maxsize=256)
def _cached(lat: float, lon: float) -> str | None:
    try:
        return _look_up(lat, lon)
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        # A missing or damaged map must not stop the hands or the screens.
        _LOG.exception("cannot name a location; showing the distance instead")
        return None


def region_name(lat: float | None, lon: float | None) -> str | None:
    """The Minnesota city, US state or country at a position.

    Returns:
        A short name, or ``None`` when there is no position or it is out at
        sea. Screens ask every few seconds, so answers are remembered.
    """
    if lat is None or lon is None:
        return None
    return _cached(round(lat, 4), round(lon, 4))
