"""Make the controller's map of Minnesota's cities from the Census Bureau's.

The clock names the city somebody is in without asking any online service, so
it needs the city limits themselves. This trims the Census Bureau's file
(public domain, 1:500,000) to incorporated cities and to what the lookup reads.

    https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_27_place_500k.zip
    python tools/make_mn_cities.py cb_2023_27_place_500k.zip

Output: ``controller/clockd/data/mn-cities.json``. Each city is ``[name, rings]``
and each ring is a flat list, in units of 1/10000 degree (about 10 m): the first
longitude and latitude, then the step to each next point.
"""

from __future__ import annotations

import json
import struct
import sys
import zipfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "controller" / "clockd" / "data" / "mn-cities.json"
SCALE = 10_000
CITY = "25"  # the Census code for an incorporated city; 57 is a named unincorporated spot


def read_table(raw: bytes) -> list[dict[str, str]]:
    """The rows of a dBASE table, as text."""
    count, header, size = struct.unpack("<IHH", raw[4:12])
    fields = []
    for at in range(32, header - 1, 32):
        fields.append((raw[at : at + 11].split(b"\0")[0].decode("ascii"), raw[at + 16]))
    rows = []
    for index in range(count):
        at = header + index * size + 1  # one byte of "deleted" flag
        row = {}
        for name, width in fields:
            row[name] = raw[at : at + width].decode("utf-8").strip()
            at += width
        rows.append(row)
    return rows


def read_polygons(raw: bytes) -> list[list[list[tuple[float, float]]]]:
    """The rings of every polygon record in a shapefile."""
    shapes = []
    at = 100
    while at < len(raw):
        words = struct.unpack(">i", raw[at + 4 : at + 8])[0]
        body = raw[at + 8 : at + 8 + words * 2]
        at += 8 + words * 2
        kind = struct.unpack("<i", body[:4])[0]
        if kind != 5:
            raise ValueError(f"expected polygons, found shape type {kind}")
        parts, points = struct.unpack("<2i", body[36:44])
        starts = [*struct.unpack(f"<{parts}i", body[44 : 44 + 4 * parts]), points]
        flat = struct.unpack(f"<{points * 2}d", body[44 + 4 * parts : 44 + 4 * parts + 16 * points])
        pairs = list(zip(flat[::2], flat[1::2], strict=True))
        shapes.append([pairs[a:b] for a, b in zip(starts, starts[1:], strict=False)])
    return shapes


def pack(ring: list[tuple[float, float]]) -> list[int]:
    """One ring as whole-number steps, without points that round to the same place."""
    flat: list[int] = []
    last = (0, 0)
    for lon, lat in ring:
        point = (round(lon * SCALE), round(lat * SCALE))
        if flat and point == last:
            continue
        flat += [point[0] - last[0], point[1] - last[1]]
        last = point
    return flat


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with zipfile.ZipFile(sys.argv[1]) as archive:
        stem = next(n for n in archive.namelist() if n.endswith(".shp"))[:-4]
        rows = read_table(archive.read(stem + ".dbf"))
        shapes = read_polygons(archive.read(stem + ".shp"))
    cities = [
        [row["NAME"], [pack(ring) for ring in rings]]
        for row, rings in zip(rows, shapes, strict=True)
        if row["LSAD"] == CITY
    ]
    cities.sort(key=lambda city: city[0])
    OUT.parent.mkdir(exist_ok=True)
    text = json.dumps(
        {"source": f"US Census Bureau, {Path(stem).name}", "scale": SCALE, "cities": cities},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    OUT.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"{len(cities)} cities, {OUT.stat().st_size / 1024:.0f} KB -> {OUT}")


if __name__ == "__main__":
    main()
