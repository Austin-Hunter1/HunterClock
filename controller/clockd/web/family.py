"""The family page: where everybody is, for anybody on the house WiFi.

This is the one part of the UI that works without the admin password, so it is
kept apart from ``app.py`` and shares none of its endpoints.  Three rules:

* **Looking** is allowed by network.  The address checked is the real peer of
  the TCP connection; ``X-Forwarded-For`` and friends are never believed, and
  their presence on a loopback connection means a proxy is in front of us, so
  that is refused rather than treated as "local".
* **The answer is a short allow-list** built field by field in
  :func:`family_state`, not a trimmed copy of the admin snapshot, so a new field
  there cannot leak here.  Coordinates are rounded to about a kilometre.
* **Moving a hand** needs a PIN by default and always needs a same-origin
  request.  STOP needs the second but not the first: nobody should have to
  remember a PIN to stop a motor.

The ``Host`` header is checked too.  Without a password, a hostile web page
could otherwise point its own domain name at the clock's address (DNS
rebinding) and read this from inside a visitor's browser.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import math
import time
from collections import deque
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.requests import HTTPConnection

from ..auth import make_session_token, read_session_token, secret_key
from ..config import FamilyWeb
from ..engine import Engine
from ..picolink import CommandFailed, LinkError
from ..state import DISPLAY_HOME, DISPLAY_STALE, DISPLAY_UNKNOWN, HOME_RADIUS_KM, clean_place

#: Cookie that says "this browser typed the PIN". Not the admin session.
FAMILY_COOKIE = "clockd_family"

#: How often the live socket sends a snapshot, in seconds.
PUSH_INTERVAL_S = 2.0

#: Decimal places on coordinates: 2 is about a kilometre.
COORD_DP = 2

#: Furthest one press may turn a hand, in degrees.
MAX_NUDGE_DEG = 10.0

#: Wrong PINs allowed in the window, per address and from everybody together.
#: The second is what makes a four-digit PIN worth having on a network where
#: changing address is easy.
PIN_WINDOW_S = 300.0
PIN_TRIES_PER_CLIENT = 5
PIN_TRIES_TOTAL = 20

#: Where the Videos tab's files live, under ``paths.var_dir``: ``<slug>.mp4``
#: and ``<slug>.jpg``. Home videos, so on the Pi only and never in git.
VIDEO_DIR = "family-videos"

#: Suffixes that public DNS cannot point at this house.
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".ts.net")

#: Headers a proxy adds. Seen on a loopback connection, "local" is not local.
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host")

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self' ws: wss:; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}


class PinBody(BaseModel):
    """The PIN, as typed."""

    pin: str = Field(..., max_length=64)


class HandBody(BaseModel):
    """One hand."""

    person: str = Field(..., max_length=64)


class NudgeBody(HandBody):
    """Turn one hand a little."""

    degrees: float = Field(..., ge=-MAX_NUDGE_DEG, le=MAX_NUDGE_DEG, allow_inf_nan=False)


# -- who may look -------------------------------------------------------------


def client_allowed(conn: HTTPConnection, family: FamilyWeb) -> bool:
    """Is the real peer on a network that may see the page?"""
    if conn.client is None:
        return False
    try:
        address = ipaddress.ip_address(conn.client.host.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    if address.is_loopback and any(name in conn.headers for name in PROXY_HEADERS):
        return False
    networks = (ipaddress.ip_network(item) for item in family.networks)
    return any(address.version == net.version and address in net for net in networks)


def host_allowed(conn: HTTPConnection, family: FamilyWeb) -> bool:
    """Was the page opened by an address or a name that belongs to this house?"""
    try:
        name = (urlsplit("//" + conn.headers.get("host", "")).hostname or "").rstrip(".")
    except ValueError:
        return False
    if not name:
        return False
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(name)
        return True
    if "." not in name or name.endswith(LOCAL_SUFFIXES):
        return True
    return name in {extra.lower() for extra in family.extra_hosts}


def same_origin(conn: HTTPConnection) -> bool:
    """Did this come from our own page? A missing ``Origin`` is a no."""
    origin = conn.headers.get("origin", "")
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and parts.netloc.lower() == (
        conn.headers.get("host", "").lower()
    )


class PinGuard:
    """Checks the PIN and remembers the wrong ones."""

    def __init__(self, family: FamilyWeb, secret: str):
        self.family = family
        # Its own key, with the PIN in it: this token can never pass as
        # an admin session, and changing the PIN signs everybody out.
        self.key = f"{secret}|family-zero|{family.pin}"
        self._tries: deque[tuple[float, str]] = deque()

    def retry_after(self, client: str) -> int:
        """Seconds until this client may try again; 0 for now."""
        now = time.monotonic()
        while self._tries and now - self._tries[0][0] > PIN_WINDOW_S:
            self._tries.popleft()
        mine = [at for at, who in self._tries if who == client]
        waits = [0.0]
        if len(mine) >= PIN_TRIES_PER_CLIENT:
            waits.append(mine[-PIN_TRIES_PER_CLIENT] + PIN_WINDOW_S - now)
        if len(self._tries) >= PIN_TRIES_TOTAL:
            waits.append(self._tries[-PIN_TRIES_TOTAL][0] + PIN_WINDOW_S - now)
        return math.ceil(max(waits))

    def check(self, client: str, pin: str) -> bool:
        """Is this the PIN? Remembers a wrong one."""
        good = bool(self.family.pin) and hmac.compare_digest(
            pin.encode("utf-8"), self.family.pin.encode("utf-8")
        )
        if not good:
            self._tries.append((time.monotonic(), client))
        return good

    def issue(self) -> str:
        """A token for a browser that typed the PIN."""
        return make_session_token(
            self.key, max_age_s=self.family.unlock_minutes * 60.0, subject="family-zero"
        )

    def valid(self, token: str | None) -> bool:
        """Is this token one of ours, and current?"""
        return read_session_token(self.key, token) is not None


# -- what they see ------------------------------------------------------------


def family_person(state, stale_after_s: float, now: float) -> dict[str, Any]:
    """The few facts about one person that the family page shows."""
    pretend = state.override is not None and state.override.active(now)
    kind = state.display_status(stale_after_s, now)
    if state.source == "manual" and not pretend:
        # A test location that has ended, for somebody with no real one to go
        # back to. The engine keeps the made-up numbers; do not show them.
        kind = DISPLAY_UNKNOWN
    known = kind != DISPLAY_UNKNOWN
    text = state.display_text(stale_after_s, now)
    if kind == DISPLAY_STALE and state.distance_km <= HOME_RADIUS_KM:
        # The little screens say "0.0 km away" here; a phone has room to be clear.
        text = "HOME"
    lat, lon = state.position(now) if known else (None, None)
    return {
        "name": state.name,
        "slug": state.slug,
        "color": state.color,
        "level": state.level,
        "enabled": state.enabled,
        "state": kind,
        "text": text if known else "no location yet",
        "place": clean_place(state.place) if known and kind != DISPLAY_HOME else None,
        "age_s": round(state.seconds_since_seen(now)) if known else None,
        # Where the person is, not where the hand is. An unknown person has no
        # angle at all, even though the config fallback gave the engine one.
        "angle_deg": round(state.target_deg, 1) if known and state.target_deg is not None else None,
        "lat": round(lat, COORD_DP) if lat is not None else None,
        "lon": round(lon, COORD_DP) if lon is not None else None,
        "pretend": pretend,
        "hand_set": state.verified,
        "hand_moving": state.moving,
    }


def video_file(engine: Engine, slug: str, kind: str) -> Path:
    """Where this person's clip (``mp4``) or still (``jpg``) would be."""
    return engine.config.var_path(VIDEO_DIR) / f"{slug}.{kind}"


def video_version(engine: Engine, slug: str) -> int | None:
    """Changes when the clip does, so browsers can keep it; ``None`` for no clip."""
    try:
        return int(video_file(engine, slug, "mp4").stat().st_mtime)
    except OSError:
        return None


def family_state(engine: Engine) -> dict[str, Any]:
    """Everything the family page is told. Add to it deliberately."""
    engine.refresh_positions()
    now = time.time()
    stale_after = engine.config.filtering.stale_after_s
    home = engine.config.home
    hass = engine.sources.get("hass")
    return {
        "at": now,
        "home": {
            "name": home.name,
            "lat": round(home.lat, COORD_DP),
            "lon": round(home.lon, COORD_DP),
        },
        "people": [
            {**family_person(p, stale_after, now), "video": video_version(engine, p.slug)}
            for p in engine.people.values()
        ],
        "motors_connected": engine.link.connected,
        "locations_quiet": bool(hass is not None and hass.is_quiet()),
        "zeroing": zeroing_mode(engine.config.web.family),
    }


def zeroing_mode(family: FamilyWeb) -> str:
    """``open``, ``pin``, ``no-pin`` (PIN wanted but never set) or ``off``."""
    if family.zeroing == "pin" and not family.pin:
        return "no-pin"
    return family.zeroing


# -- routes -------------------------------------------------------------------


def create_family_router(
    engine: Engine, templates: Jinja2Templates, *, sim: bool = False
) -> APIRouter:
    """Build the ``/family`` routes around a running engine."""
    config = engine.config
    family = config.web.family
    guard = PinGuard(family, secret_key(config.web.secret_key_env))

    def may_look(request: Request, response: Response) -> None:
        """Every request: right network, right host name."""
        if not client_allowed(request, family) or not host_allowed(request, family):
            raise HTTPException(403, "This page only works on the home WiFi.")
        response.headers["Cache-Control"] = "no-store"

    def from_our_page(request: Request) -> None:
        """Every write: refuse anything another web site could have sent."""
        if not same_origin(request) or request.headers.get("x-clock-family") != "1":
            raise HTTPException(403, "That did not come from the clock's own page.")

    def unlocked(request: Request) -> bool:
        """May this browser move a hand?"""
        mode = zeroing_mode(family)
        if mode == "open":
            return True
        return mode == "pin" and guard.valid(request.cookies.get(FAMILY_COOKIE))

    def may_zero(request: Request) -> None:
        """Writes that turn a motor: switched on, unlocked, and connected."""
        if zeroing_mode(family) in ("off", "no-pin"):
            raise HTTPException(403, "Setting the hands is switched off on this clock.")
        if not unlocked(request):
            raise HTTPException(401, "Enter the family PIN first.")
        if not engine.link.connected:
            raise HTTPException(503, "The clock's motors are not connected right now.")

    router = APIRouter(prefix="/family", dependencies=[Depends(may_look)])
    write = [Depends(from_our_page)]
    motor = [Depends(from_our_page), Depends(may_zero)]

    def who(request: Request) -> str:
        return request.client.host if request.client else "?"

    def hand(slug: str):
        """The person whose hand this is, or a 404."""
        state = engine.people.get(slug)
        if state is None or not state.enabled:
            raise HTTPException(404, "There is no such hand.")
        return state

    def failed(exc: Exception) -> HTTPException:
        """Log the real reason; tell the family something useful."""
        engine.events.error(f"family page action failed: {exc}")
        return HTTPException(503, "The clock's motors did not answer. Nothing was changed.")

    @router.get("", response_class=HTMLResponse)
    async def family_page(request: Request) -> Response:
        """The page itself."""
        return templates.TemplateResponse(
            request,
            "family.html",
            {"title": config.web.title, "sim": sim},
            headers=SECURITY_HEADERS,
        )

    @router.get("/how", response_class=HTMLResponse)
    async def how_page(request: Request) -> Response:
        """How the clock works, in plain words and then in engineering ones."""
        return templates.TemplateResponse(
            request, "how.html", {"title": config.web.title}, headers=SECURITY_HEADERS
        )

    @router.get("/api/state")
    async def state() -> dict[str, Any]:
        """One snapshot, for the polling fallback."""
        return family_state(engine)

    @router.get("/video/{slug}.{kind}")
    async def video(slug: str, kind: Literal["mp4", "jpg"]) -> Response:
        """One person's portrait, as on their little screen."""
        # Only names from the config reach the disk.
        if slug not in engine.people or not video_file(engine, slug, kind).is_file():
            raise HTTPException(404, "There is no video for that person.")
        return FileResponse(
            video_file(engine, slug, kind),
            media_type={"mp4": "video/mp4", "jpg": "image/jpeg"}[kind],
            # The address has the version in it, so it can be kept.
            headers={
                "Cache-Control": "private, max-age=604800",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
            },
        )

    @router.get("/api/zero/session")
    async def session(request: Request) -> dict[str, bool]:
        """Does this browser still need to type the PIN?"""
        return {"unlocked": unlocked(request)}

    @router.post("/api/zero/unlock", dependencies=write)
    async def unlock(request: Request, body: PinBody) -> Response:
        """Swap the PIN for a short-lived cookie."""
        if zeroing_mode(family) != "pin":
            raise HTTPException(409, "This clock is not using a PIN.")
        client = who(request)
        wait = guard.retry_after(client)
        if wait:
            minutes = math.ceil(wait / 60)
            raise HTTPException(
                429,
                f"Too many wrong PINs. Try again in {minutes} minute{'s' if minutes > 1 else ''}.",
                headers={"Retry-After": str(wait)},
            )
        if not guard.check(client, body.pin.strip()):
            engine.events.error(f"wrong family PIN from {client}")
            raise HTTPException(401, "That PIN is not right.")
        engine.events.action(f"family page: hands unlocked from {client}")
        response = JSONResponse({"ok": True})
        response.set_cookie(
            FAMILY_COOKIE,
            guard.issue(),
            httponly=True,
            samesite="strict",
            max_age=int(family.unlock_minutes * 60),
            path="/family",
        )
        return response

    @router.post("/api/zero/lock", dependencies=write)
    async def lock() -> Response:
        """Forget the PIN on this browser."""
        response = JSONResponse({"ok": True})
        response.delete_cookie(FAMILY_COOKIE, path="/family")
        return response

    @router.post("/api/zero/nudge", dependencies=motor)
    async def nudge(body: NudgeBody) -> dict[str, bool]:
        """Turn one hand a few degrees."""
        person = hand(body.person)
        engine.hold(person.slug)
        try:
            await engine.jog(person.slug, body.degrees)
        except (LinkError, CommandFailed) as exc:
            raise failed(exc) from exc
        return {"ok": True}

    @router.post("/api/zero/set", dependencies=motor)
    async def set_here(body: HandBody) -> dict[str, bool]:
        """"This hand is at 12"."""
        person = hand(body.person)
        engine.refresh_positions()
        if person.moving:
            raise HTTPException(409, "The hand is still moving. Wait for it to stop first.")
        try:
            await engine.set_zero(person.slug)
        except (LinkError, CommandFailed) as exc:
            raise failed(exc) from exc
        # Leave it pointing at 12 long enough for them to look at it.
        engine.hold(person.slug)
        return {"ok": True}

    @router.post("/api/zero/go", dependencies=motor)
    async def go(body: HandBody) -> dict[str, bool]:
        """Send one hand that has been set to where its person is."""
        person = hand(body.person)
        if not person.verified:
            raise HTTPException(409, "Set this hand at 12 first.")
        if family_person(person, config.filtering.stale_after_s, time.time())["angle_deg"] is None:
            raise HTTPException(409, f"Nobody knows where {person.name} is yet.")
        engine.release_hold(person.slug)
        moved = await engine.apply_target(person.slug, force=True)
        if person.fault:
            raise failed(RuntimeError(person.fault))
        return {"ok": True, "moved": moved}

    @router.post("/api/stop", dependencies=write)
    async def stop() -> dict[str, bool]:
        """Stop every hand. No PIN: see the module docstring."""
        engine.hold()
        try:
            await engine.stop_all()
        except (LinkError, CommandFailed) as exc:
            engine.events.error(f"family page STOP failed: {exc}")
            raise HTTPException(
                503,
                "The clock did not answer. If a hand is still moving, unplug the clock.",
            ) from exc
        return {"ok": True}

    return router


def create_family_socket(engine: Engine):
    """The live feed: the same snapshot as ``/family/api/state``, pushed."""
    family = engine.config.web.family

    async def family_ws(socket: WebSocket) -> None:
        # Browsers let any site open a WebSocket to any address, so this needs
        # the Origin check that ordinary reads get from the same-origin policy.
        if not (
            client_allowed(socket, family) and host_allowed(socket, family) and same_origin(socket)
        ):
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            while True:
                await socket.send_json(family_state(engine))
                await asyncio.sleep(PUSH_INTERVAL_S)
        except (WebSocketDisconnect, asyncio.CancelledError):
            return
        except Exception:
            with contextlib.suppress(Exception):
                await socket.close()

    return family_ws
