"""Asking Alarmio WHAT is wrong with a faulty device: bounded, cached, https-only, never raises."""

from __future__ import annotations

import httpx

from custom_components.alarmio_health.malfunction_detail import MalfunctionDetailFetcher
from custom_components.alarmio_health.models import DeviceHealth

URL = "https://api.example.test"
TOKEN = "tok-secret"  # noqa: S105


def _dev(name="Door", malfunctions=1, device_id="D1", hub_id="H1"):
    return DeviceHealth(name, True, malfunctions, 80, 2, device_id, hub_id)


def _fetcher(handler, clock=None, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return MalfunctionDetailFetcher(client, clock=clock or (lambda: 0.0), **kw)


async def test_fetches_detail_for_a_faulty_device_only():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"malfunctions": ["LOW_BATTERY"]})

    out = await _fetcher(handler).details(URL, TOKEN, "U1", [_dev(), _dev("Fine", 0, "D2")])
    assert out == {"D1": ("Low battery",)}
    assert len(seen) == 1
    assert str(seen[0].url) == f"{URL}/api/user/U1/hubs/H1/devices/D1"
    assert seen[0].headers["X-Session-Token"] == TOKEN


async def test_a_count_only_answer_gives_no_detail_but_is_not_an_error():
    out = await _fetcher(lambda r: httpx.Response(200, json={"malfunctions": 1})).details(URL, TOKEN, "U1", [_dev()])
    assert out == {"D1": ()}


async def test_a_device_without_ids_is_skipped():
    called = []
    out = await _fetcher(lambda r: called.append(r) or httpx.Response(200, json={})).details(
        URL, TOKEN, "U1", [_dev(device_id=None), _dev(hub_id=None)]
    )
    assert out == {} and called == []


async def test_http_is_refused_so_the_token_never_travels_in_clear():
    called = []
    out = await _fetcher(lambda r: called.append(r) or httpx.Response(200, json={})).details(
        "http://api.example.test", TOKEN, "U1", [_dev()]
    )
    assert out == {} and called == []


async def test_missing_session_or_user_does_nothing():
    f = _fetcher(lambda r: httpx.Response(500))
    assert await f.details(URL, None, "U1", [_dev()]) == {}
    assert await f.details(URL, TOKEN, None, [_dev()]) == {}
    assert await f.details(None, TOKEN, "U1", [_dev()]) == {}


async def test_ids_are_url_encoded_so_they_cannot_change_the_path():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"malfunctions": []})

    await _fetcher(handler).details(URL, TOKEN, "U1", [_dev(device_id="a/../b", hub_id="h?x=1")])
    assert "/hubs/h%3Fx%3D1/devices/a%2F..%2Fb" in str(seen[0].url)


async def test_redirects_are_not_followed_so_the_token_stays_on_one_host():
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://evil.test/steal"})

    assert await _fetcher(handler).details(URL, TOKEN, "U1", [_dev()]) == {}
    assert hosts == ["api.example.test"]  # the token never reached evil.test


async def test_results_are_cached_for_the_ttl_then_refreshed():
    calls = []
    now = [0.0]

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"malfunctions": ["X"]})

    f = _fetcher(handler, clock=lambda: now[0], ttl=600.0)
    await f.details(URL, TOKEN, "U1", [_dev()])
    now[0] = 599.0
    await f.details(URL, TOKEN, "U1", [_dev()])
    assert len(calls) == 1
    now[0] = 601.0
    await f.details(URL, TOKEN, "U1", [_dev()])
    assert len(calls) == 2


async def test_a_failure_keeps_the_last_good_answer_and_backs_off():
    now = [0.0]
    replies = [httpx.Response(200, json={"malfunctions": ["OLD"]}), httpx.Response(500), httpx.Response(500)]
    calls = []

    def handler(request):
        calls.append(request)
        return replies[len(calls) - 1]

    f = _fetcher(handler, clock=lambda: now[0], ttl=600.0, retry_after=60.0)
    assert await f.details(URL, TOKEN, "U1", [_dev()]) == {"D1": ("Old",)}
    now[0] = 700.0  # expired: refresh fails, the old text is still the best we know
    assert await f.details(URL, TOKEN, "U1", [_dev()]) == {"D1": ("Old",)}
    now[0] = 720.0  # inside the back-off: no new request
    await f.details(URL, TOKEN, "U1", [_dev()])
    assert len(calls) == 2


async def test_only_a_handful_of_devices_are_asked_per_call():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"malfunctions": ["X"]})

    devices = [_dev(f"d{i}", 1, f"D{i}", "H1") for i in range(20)]
    out = await _fetcher(handler, max_devices=5).details(URL, TOKEN, "U1", devices)
    assert len(calls) == 5 and len(out) == 5


async def test_network_errors_never_raise():
    def handler(request):
        raise httpx.ConnectError("down")

    assert await _fetcher(handler).details(URL, TOKEN, "U1", [_dev()]) == {}


async def test_a_non_json_reply_never_raises():
    assert await _fetcher(lambda r: httpx.Response(200, text="<html>")).details(URL, TOKEN, "U1", [_dev()]) == {}


async def test_the_token_is_never_logged(caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    await _fetcher(lambda r: httpx.Response(500)).details(URL, TOKEN, "U1", [_dev()])
    assert TOKEN not in caplog.text
