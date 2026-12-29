"""The family page: who may look, what they are told, and who may move a hand."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from clockd import geo
from clockd.auth import hash_password
from clockd.config import ConfigError, load_config
from clockd.web import create_app
from clockd.web import family as family_module
from clockd.web.auth import COOKIE_NAME
from clockd.web.family import FAMILY_COOKIE

HOST = "weasley-clock.local:8080"
ORIGIN = f"http://{HOST}"
OURS = {"Origin": ORIGIN, "X-Clock-Family": "1"}
PIN = "4821"
API = "/family/api/"


@pytest.fixture
def browser(stack, tmp_path):
    """Make a client that connects from a given address."""
    stack.config.web.password_hash = hash_password("clockpassword", iterations=10)
    stack.config.web.family.pin = PIN
    made = {}

    def make(address="192.168.1.50", base=ORIGIN, **headers):
        if "app" not in made:
            made["app"] = create_app(
                stack.engine, sim=True, config_path=tmp_path / "clock.yaml", repo_root=tmp_path
            )
        transport = httpx.ASGITransport(app=made["app"], client=(address, 50000))
        return httpx.AsyncClient(transport=transport, base_url=base, headers=headers)

    return make


async def unlock(http, pin=PIN):
    return await http.post(API + "zero/unlock", json={"pin": pin}, headers=OURS)


# -- who may look --------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    ["192.168.1.50", "10.0.0.9", "172.16.4.4", "100.101.102.103", "127.0.0.1", "::1",
     "fe80::1%wlan0", "fd7a:115c:a1e0::5", "::ffff:192.168.1.50"],
)
async def test_the_home_network_and_the_tailnet_need_no_password(browser, address):
    http = browser(address)
    assert (await http.get("/family")).status_code == 200
    assert (await http.get(API + "state")).status_code == 200


@pytest.mark.parametrize(
    "address",
    ["8.8.8.8", "172.32.0.1", "100.128.0.1", "2001:4860::1", "::ffff:8.8.8.8", "nonsense"],
)
async def test_everywhere_else_is_refused(browser, address):
    http = browser(address)
    for path in ("/family", API + "state", API + "zero/session"):
        assert (await http.get(path)).status_code == 403, path
    assert (await http.post(API + "stop", headers=OURS)).status_code == 403


async def test_forwarding_headers_are_never_believed(browser):
    outside = browser("8.8.8.8", **{"X-Forwarded-For": "192.168.1.50"})
    assert (await outside.get(API + "state")).status_code == 403
    # Through a proxy on the Pi itself, everybody would look like loopback.
    proxied = browser("127.0.0.1", **{"X-Forwarded-For": "8.8.8.8"})
    assert (await proxied.get(API + "state")).status_code == 403


@pytest.mark.parametrize(
    ("host", "status"),
    [("192.168.1.20:8080", 200), ("weasley-clock:8080", 200), ("[fe80::1]:8080", 200),
     ("weasley-clock.tail1234.ts.net:8080", 200), ("evil.example.com:8080", 403),
     ("weasley-clock.local.evil.com", 403)],
)
async def test_a_rebound_domain_name_is_refused(browser, host, status):
    response = await browser().get(API + "state", headers={"Host": host})
    assert response.status_code == status


async def test_it_does_not_open_any_admin_page_or_api(browser):
    http = browser()
    await unlock(http)
    for path in ("/api/state", "/api/config", "/api/logs", "/api/system"):
        assert (await http.get(path)).status_code == 401, path
    assert (await http.post("/api/jog", json={"person": "evan", "degrees": 1})).status_code == 401
    for path in ("/", "/control", "/config", "/logs", "/system"):
        assert (await http.get(path)).status_code == 303, path


async def test_the_pin_cookie_is_not_an_admin_session(browser):
    http = browser()
    token = (await unlock(http)).cookies[FAMILY_COOKIE]
    assert (await http.get("/api/state", cookies={COOKIE_NAME: token})).status_code == 401


async def test_it_can_be_switched_off(browser, stack):
    stack.config.web.family.enabled = False
    assert (await browser().get("/family")).status_code == 404


# -- what they are told --------------------------------------------------------


async def people(http):
    data = (await http.get(API + "state")).json()
    return {p["slug"]: p for p in data["people"]}, data


async def test_only_the_listed_fields_are_sent(browser):
    _, data = await people(browser())
    assert set(data) == {
        "at", "home", "people", "motors_connected", "locations_quiet", "zeroing",
    }
    assert set(data["people"][0]) == {
        "name", "slug", "color", "level", "enabled", "state", "text", "place", "age_s",
        "angle_deg", "lat", "lon", "pretend", "hand_set", "hand_moving", "video",
    }


async def test_coordinates_are_rounded(browser, stack):
    await stack.publish_generic("evan", lat=52.229676, lon=21.012229)
    evan, data = await people(browser())
    assert (evan["evan"]["lat"], evan["evan"]["lon"]) == (52.23, 21.01)
    assert data["home"]["lat"] == round(stack.config.home.lat, 2)
    assert "52.229" not in json.dumps(data)


async def test_the_dial_angle_is_the_person_not_the_hand(browser, stack):
    """Nothing is zeroed, so the hand has not moved; the page must not care."""
    await stack.publish_generic("evan", lat=52.2297, lon=21.0122)
    state = stack.engine.state("evan")
    assert not state.verified
    evan = (await people(browser()))[0]["evan"]
    assert evan["angle_deg"] == pytest.approx(state.target_deg, abs=0.06)
    assert evan["angle_deg"] != pytest.approx(state.actual_deg or 0.0, abs=1)
    assert evan["hand_set"] is False


async def test_it_works_with_the_pico_unplugged(browser, stack):
    await stack.link.close()
    await stack.publish_generic("evan", lat=52.2297, lon=21.0122)
    everyone, data = await people(browser())
    assert data["motors_connected"] is False
    assert everyone["evan"]["angle_deg"] is not None


async def test_an_unknown_person_has_no_angle(browser, stack):
    """The config fallback gives the engine a target; it is not a sighting."""
    assert stack.engine.state("evan").target_deg is not None
    evan = (await people(browser()))[0]["evan"]
    assert evan["state"] == "unknown"
    assert (evan["angle_deg"], evan["lat"], evan["age_s"]) == (None, None, None)


async def test_a_stale_person_says_so_and_keeps_the_last_place(browser, stack):
    home = stack.config.home
    await stack.publish_generic("becky", lat=home.lat, lon=home.lon)
    stack.engine.state("becky").last_seen = time.time() - 8 * 3600
    becky = (await people(browser()))[0]["becky"]
    assert (becky["state"], becky["text"]) == ("stale", "HOME")
    assert becky["age_s"] == pytest.approx(8 * 3600, abs=5)


async def test_a_test_location_is_marked(browser, stack):
    await stack.engine.set_override("evan", lat=10.0, lon=20.0)
    assert (await people(browser()))[0]["evan"]["pretend"] is True


async def test_a_finished_test_location_is_not_shown_as_real(browser, stack):
    await stack.engine.set_override("evan", lat=10.0, lon=20.0)
    await stack.engine.clear_override("evan")
    evan = (await people(browser()))[0]["evan"]
    assert (evan["state"], evan["text"], evan["angle_deg"]) == ("unknown", "no location yet", None)


async def test_the_page_needs_nothing_from_the_internet(browser):
    response = await browser().get("/family")
    assert "https://" not in response.text
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"


# -- moving a hand -------------------------------------------------------------

MOTOR = [
    ("zero/nudge", {"person": "evan", "degrees": 1}),
    ("zero/set", {"person": "evan"}),
    ("zero/go", {"person": "evan"}),
]


@pytest.mark.parametrize(("path", "body"), MOTOR)
async def test_moving_a_hand_needs_the_pin(browser, path, body):
    response = await browser().post(API + path, json=body, headers=OURS)
    assert response.status_code == 401


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Clock-Family": "1"}, {"Origin": ORIGIN},
     {"Origin": "http://evil.example.com", "X-Clock-Family": "1"},
     {"Origin": "null", "X-Clock-Family": "1"}],
)
async def test_another_web_site_cannot_do_it(browser, headers):
    http = browser()
    assert (await unlock(http)).status_code == 200
    for path, body in [*MOTOR, ("stop", {}), ("zero/unlock", {"pin": PIN})]:
        response = await http.post(API + path, json=body, headers=headers)
        assert response.status_code == 403, path


async def test_the_whole_flow(browser, stack):
    await stack.publish_generic("evan", lat=52.2297, lon=21.0122)
    http = browser()
    assert (await http.get(API + "zero/session")).json() == {"unlocked": False}
    assert (await unlock(http)).status_code == 200
    assert (await http.get(API + "zero/session")).json() == {"unlocked": True}

    before = stack.engine.link.positions[1]
    body = {"person": "evan", "degrees": 10}
    assert (await http.post(API + "zero/nudge", json=body, headers=OURS)).status_code == 200
    await stack.settle()
    assert stack.engine.link.positions[1] != before

    refused = await http.post(API + "zero/go", json={"person": "evan"}, headers=OURS)
    assert refused.status_code == 409  # not set at 12 yet

    response = await http.post(API + "zero/set", json={"person": "evan"}, headers=OURS)
    assert response.status_code == 200
    assert stack.engine.state("evan").verified
    assert not stack.engine.state("becky").verified

    response = await http.post(API + "zero/go", json={"person": "evan"}, headers=OURS)
    assert response.json() == {"ok": True, "moved": True}
    await stack.settle(8.0)
    state = stack.engine.state("evan")
    assert state.actual_deg == pytest.approx(state.target_deg, abs=0.5)

    await http.post(API + "zero/lock", headers=OURS)
    assert (await http.get(API + "zero/session")).json() == {"unlocked": False}


async def test_a_new_location_does_not_pull_the_hand_away(browser, stack):
    """Re-zeroing a hand that is already in use: a fix arrives mid-nudge."""
    await stack.zero_all()
    http = browser()
    await unlock(http)
    await http.post(API + "zero/nudge", json={"person": "evan", "degrees": 1}, headers=OURS)
    target = stack.engine.state("evan").target_steps
    await stack.publish_generic("evan", lat=52.2297, lon=21.0122)
    assert stack.engine.state("evan").target_steps == target
    stack.engine.release_hold("evan")
    assert await stack.engine.apply_target("evan")


async def test_stop_needs_no_pin_and_stays_stopped(browser, stack):
    await stack.zero_all()
    http = browser()
    # Simulated time runs at 20x; crawl, so STOP always lands mid-move.
    await stack.engine.set_motion_params(max_speed=20)
    await stack.engine.move_to_angle("evan", 170.0)
    response = await http.post(API + "stop", headers=OURS)
    assert response.status_code == 200
    assert await stack.settle()
    assert stack.engine.state("evan").actual_deg < 165
    where = stack.engine.link.positions[1]
    await stack.publish_generic("evan", lat=52.2297, lon=21.0122)
    await asyncio.sleep(0.2)
    assert stack.engine.link.positions[1] == where


@pytest.mark.parametrize("degrees", [11, -200, "NaN"])
async def test_a_nudge_is_small(browser, degrees):
    http = browser()
    await unlock(http)
    body = {"person": "evan", "degrees": degrees}
    assert (await http.post(API + "zero/nudge", json=body, headers=OURS)).status_code == 422


async def test_an_unknown_hand_is_a_404(browser):
    http = browser()
    await unlock(http)
    response = await http.post(API + "zero/set", json={"person": "ron"}, headers=OURS)
    assert response.status_code == 404


async def test_zeroing_is_refused_with_the_pico_unplugged(browser, stack):
    http = browser()
    await unlock(http)
    await stack.link.close()
    for path, body in MOTOR:
        response = await http.post(API + path, json=body, headers=OURS)
        assert response.status_code == 503, path
        assert "not connected" in response.json()["detail"]
    assert not stack.engine.state("evan").verified


async def test_with_no_pin_chosen_zeroing_is_off_rather_than_open(browser, stack):
    http = browser()
    stack.config.web.family.pin = ""
    assert (await http.get(API + "state")).json()["zeroing"] == "no-pin"
    for path, body in MOTOR:
        assert (await http.post(API + path, json=body, headers=OURS)).status_code == 403


async def test_open_mode_skips_the_pin_but_not_the_origin_check(browser, stack):
    stack.config.web.family.zeroing = "open"
    http = browser()
    path, body = MOTOR[0]
    assert (await http.post(API + path, json=body, headers=OURS)).status_code == 200
    assert (await http.post(API + path, json=body)).status_code == 403


async def test_wrong_pins_are_limited_per_address(browser):
    http = browser()
    for _ in range(family_module.PIN_TRIES_PER_CLIENT):
        assert (await unlock(http, "0000")).status_code == 401
    blocked = await unlock(http)  # even the right one, until the window passes
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0
    assert (await unlock(browser("192.168.1.51"))).status_code == 200


async def test_wrong_pins_are_limited_across_addresses(browser):
    for i in range(family_module.PIN_TRIES_TOTAL):
        assert (await unlock(browser(f"192.168.1.{i + 1}"), "0000")).status_code == 401
    assert (await unlock(browser("192.168.1.200"))).status_code == 429


# -- the pieces around it ------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "origin", "accepted"),
    [("192.168.1.50", ORIGIN, True), ("8.8.8.8", ORIGIN, False),
     ("192.168.1.50", "http://evil.example.com", False), ("192.168.1.50", None, False)],
)
async def test_the_live_feed_follows_the_same_rules(browser, address, origin, accepted):
    app = browser()._transport.app
    headers = [(b"host", HOST.encode())] + ([(b"origin", origin.encode())] if origin else [])
    scope = {"type": "websocket", "path": "/family/ws", "raw_path": b"/family/ws",
             "query_string": b"", "root_path": "", "scheme": "ws", "headers": headers,
             "client": (address, 50000), "server": ("clock", 8080), "subprotocols": []}
    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    task = asyncio.create_task(app(scope, receive, send))
    await asyncio.sleep(0.2)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    if accepted:
        assert [m["type"] for m in sent[:2]] == ["websocket.accept", "websocket.send"]
        assert "people" in json.loads(sent[1]["text"])
    else:
        assert [m["type"] for m in sent] == ["websocket.close"]


def test_a_websocket_library_is_installed():
    """Without one uvicorn serves pages but every live feed fails to connect."""
    import websockets  # noqa: F401
    from uvicorn.protocols.websockets.auto import AutoWebSocketsProtocol

    assert AutoWebSocketsProtocol is not None


def test_a_bad_network_in_the_config_is_an_error(tmp_path):
    path = tmp_path / "clock.yaml"
    path.write_text(
        "version: 1\npeople: [{name: Evan, level: 2}]\nweb: {family: {networks: [home]}}\n"
    )
    with pytest.raises(ConfigError):
        load_config(path)


def test_the_diagnostic_bundle_leaves_the_pin_out(tmp_path):
    from clockd.web.app import _sanitised_config_text

    path = tmp_path / "clock.yaml"
    path.write_text('web:\n  family:\n    pin: "4821"\n')
    assert "4821" not in _sanitised_config_text(path)


@pytest.mark.parametrize(
    ("written", "pin"),
    [('"4821"', "4821"), ("4821", "4821"), ('"0123"', "0123"), ('""', ""),
     ("0123", None), ('"123"', None), ('"12345"', None), ('"12a4"', None)],
)
def test_the_pin_is_four_digits(tmp_path, written, pin):
    path = tmp_path / "clock.yaml"
    path.write_text(
        "version: 1\npeople: [{name: Evan, level: 2}]\n"
        f"web:\n  family:\n    pin: {written}\n"
    )
    if pin is None:
        with pytest.raises(ConfigError, match="four digits"):
            load_config(path)
    else:
        assert load_config(path).web.family.pin == pin


# -- the videos ----------------------------------------------------------------


@pytest.fixture
def clip(stack):
    """Evan has a video, and something private sits beside the folder."""
    folder = stack.config.var_path(family_module.VIDEO_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "evan.mp4").write_bytes(b"0123456789")
    (folder / "evan.jpg").write_bytes(b"jpeg")
    (folder / "stranger.mp4").write_bytes(b"private")
    (folder.parent / "secret.mp4").write_bytes(b"private")
    return folder


async def test_state_says_who_has_a_video(browser, clip):
    people = (await browser().get(API + "state")).json()["people"]
    videos = {p["slug"]: p["video"] for p in people}
    assert isinstance(videos.pop("evan"), int)
    assert set(videos.values()) == {None}


async def test_a_video_can_be_fetched_in_parts(browser, clip):
    http = browser()
    whole = await http.get("/family/video/evan.mp4?v=1")
    assert (whole.status_code, whole.content) == (200, b"0123456789")
    assert whole.headers["content-type"] == "video/mp4"
    assert whole.headers["cache-control"].startswith("private")
    part = await http.get("/family/video/evan.mp4", headers={"Range": "bytes=2-4"})
    assert (part.status_code, part.content) == (206, b"234")
    assert part.headers["content-range"] == "bytes 2-4/10"
    assert (await http.get("/family/video/evan.jpg")).headers["content-type"] == "image/jpeg"


async def test_only_the_family_s_videos_are_served(browser, clip):
    http = browser()
    for name in ("stranger.mp4", "becky.mp4", "..%2Fsecret.mp4", "%2e%2e/secret.mp4",
                 "..%5Csecret.mp4", "evan.yaml", "evan"):
        assert (await http.get(f"/family/video/{name}")).status_code in (404, 422), name


async def test_videos_stay_on_the_home_network(browser, clip):
    assert (await browser("8.8.8.8").get("/family/video/evan.mp4")).status_code == 403
    evil = browser(base="http://evil.example.com")
    assert (await evil.get("/family/video/evan.mp4")).status_code == 403


# -- the page that explains the clock ------------------------------------------

PARTS = ("idea", "where", "far", "angle", "motors", "hands", "zero", "screens")


async def test_the_explainer_follows_the_same_rules(browser):
    page = await browser().get("/family/how")
    assert page.status_code == 200
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert (await browser("8.8.8.8").get("/family/how")).status_code == 403
    rebound = browser(base="http://evil.example.com:8080")
    assert (await rebound.get("/family/how")).status_code != 200
    assert 'href="/family/how"' in (await browser().get("/family")).text


async def test_every_part_has_a_closed_engineering_section(browser):
    html = (await browser().get("/family/how")).text
    for part in PARTS:
        assert f'href="#{part}"' in html
        section = html.split(f'<section class="part" id="{part}">')[1].split("</section>")[0]
        assert section.count("<details>") == 1, part
        # The plain version comes first and has no equations in it.
        assert "<math" not in section.split("<details>")[0], part
    assert "<details open" not in html


async def test_the_explainer_is_self_contained_and_says_nothing_private(browser, stack):
    http = browser()
    html = (await http.get("/family/how")).text
    for asset in ("how.css", "how.js"):
        reply = await http.get(f"/static/{asset}")
        assert reply.status_code == 200
        assert "http://" not in reply.text and "https://" not in reply.text
    assert "https://" not in html
    assert html.count("http://") == 1  # the icon's SVG namespace, which is not fetched
    home = stack.config.home
    for coordinate in (home.lat, home.lon):
        assert f"{abs(coordinate):.2f}" not in html
    assert "Minnetonka" not in html


async def test_the_explainer_quotes_the_real_dial(browser):
    html = (await browser().get("/family/how")).text
    for km, shown in ((1, "1"), (10, "10"), (100, "100"), (1000, "1,000"), (10000, "10,000")):
        angle = f"{geo.distance_to_angle(km):.1f}".removesuffix(".0")
        assert f"<td>{shown}</td><td>{angle}&deg;</td>" in html
    assert f"{geo.MAX_DISTANCE_KM:,.0f}&nbsp;km" in html
    assert f"{geo.haversine_km(44.98, -93.27, 40.01, -105.27):,.0f}&nbsp;km" in html
