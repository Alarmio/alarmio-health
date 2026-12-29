"""Coordinator tests."""

import json
import logging
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from homeassistant.core import HomeAssistant

from custom_components.alarmio_health.const import PROBES
from custom_components.alarmio_health.coordinator import AlarmioHealthCoordinator
from custom_components.alarmio_health.heartbeat import Exchange, HeartbeatClient
from custom_components.alarmio_health.incidents import IncidentTracker
from custom_components.alarmio_health.models import DeviceHealth, FoxaceSnapshot, ProbeResult, StageTimings, Status

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)


def _snapshot(sse: bool = True) -> FoxaceSnapshot:
    return FoxaceSnapshot(
        installed=True, version="0.39.0", version_tested=True, proxy_mode=True, proxy_url="https://a.test",
        update_ok=True, seconds_since_update=10.0, sse_connected=sse, armed=False,
        devices=(DeviceHealth("Door", True, 0, 90, 2),),
    )


def _build(hass: HomeAssistant, handler, snapshot: FoxaceSnapshot) -> AlarmioHealthCoordinator:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = MagicMock()
    adapter.snapshot = AsyncMock(return_value=snapshot)
    adapter.session_token.return_value = "tok"
    store = MagicMock()
    store.async_save = AsyncMock()
    entry = MagicMock()
    entry.options = {}
    return AlarmioHealthCoordinator(hass, entry, http, adapter, IncidentTracker(), store, HeartbeatClient(http))


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True})


async def test_update_runs_all_probes(hass: HomeAssistant) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    data = await coordinator._async_update_data()
    assert set(data) == set(PROBES)
    assert data["alarmio"].status is Status.HEALTHY
    assert data["stream"].status is Status.HEALTHY


async def test_three_failed_cycles_open_and_persist_an_incident(hass: HomeAssistant) -> None:
    coordinator = _build(hass, _ok, _snapshot(sse=False))
    for _ in range(3):
        await coordinator._async_update_data()
    assert [i.probe for i in coordinator.tracker.open_incidents] == ["stream"]
    assert coordinator.store.async_save.await_count >= 1


async def test_diagnostics_only_sent_when_enabled(hass: HomeAssistant) -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/heartbeat":
            bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    coordinator = _build(hass, handler, _snapshot())
    await coordinator._async_update_data()
    assert bodies[-1]["diagnostics"] is None
    coordinator.share_diagnostics = True
    await coordinator._async_update_data()
    assert bodies[-1]["diagnostics"] is not None


async def test_failed_save_warns_once_across_cycles_and_rewarns_after_recovery(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    tracker = MagicMock()
    tracker.observe.return_value = object()  # every cycle reports a change, so a save is attempted each time
    tracker.to_dict.return_value = {}
    coordinator.tracker = tracker
    save = AsyncMock(side_effect=OSError("secret path /x"))
    coordinator.store.async_save = save

    def save_warnings() -> list[str]:
        return [r.getMessage() for r in caplog.records if "'save'" in r.getMessage()]

    with caplog.at_level(logging.WARNING):
        for _ in range(4):
            data = await coordinator._async_update_data()
        assert save.await_count == 4
        assert data["alarmio"].status is Status.HEALTHY
        assert len(save_warnings()) == 1
        assert "OSError" in save_warnings()[0]
        save.side_effect = None
        await coordinator._async_update_data()
        assert len(save_warnings()) == 1
        save.side_effect = OSError("secret again")
        await coordinator._async_update_data()
        assert len(save_warnings()) == 2
    assert "secret" not in caplog.text


async def test_tracker_warn_key_not_reset_by_other_probes_success(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    tracker = MagicMock()

    def observe(result):
        if result.probe == "tls":
            raise RuntimeError("secret")

    tracker.observe.side_effect = observe
    coordinator.tracker = tracker
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            await coordinator._async_update_data()
    assert caplog.text.count("'tracker'") == 1
    assert "secret" not in caplog.text


async def test_tracker_failure_does_not_fail_cycle(hass: HomeAssistant) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    coordinator.tracker = MagicMock()
    coordinator.tracker.observe.side_effect = RuntimeError("boom")
    coordinator.tracker.prune.side_effect = RuntimeError("boom")
    data = await coordinator._async_update_data()
    assert set(data) == set(PROBES)
    assert data["alarmio"].status is Status.HEALTHY


async def test_adapter_failure_returns_all_keys_unknown(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    coordinator.adapter.snapshot = AsyncMock(side_effect=RuntimeError("tok-secret"))
    with caplog.at_level(logging.WARNING):
        data = await coordinator._async_update_data()
    assert set(data) == set(PROBES)
    for key in ("alarmio", "tls", "foxace", "stream", "ajax"):
        assert data[key].status is Status.UNKNOWN
        assert data[key].detail
    assert all(r.status is not Status.HEALTHY for r in data.values())
    assert "secret" not in "".join(r.detail for r in data.values())
    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text


async def test_probe_and_heartbeat_exceptions_become_unknown(hass: HomeAssistant) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    coordinator.heartbeat = MagicMock()
    coordinator.heartbeat.send = AsyncMock(side_effect=ValueError("x"))
    coordinator.heartbeat.last_exchange = None  # a bare MagicMock would hand blame() mock timings
    coordinator.adapter.session_token.side_effect = KeyError("y")
    data = await coordinator._async_update_data()
    assert set(data) == set(PROBES)
    assert data["session"].status is Status.UNKNOWN
    assert data["foxace"].status is Status.HEALTHY


async def test_all_probes_share_one_timestamp(hass: HomeAssistant) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    data = await coordinator._async_update_data()
    assert len({r.checked_at for r in data.values()}) == 1


def _stub_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    """probe_tls opens a real socket; replace it with a healthy result so isolation can be asserted."""
    healthy = ProbeResult("tls", Status.HEALTHY, NOW)
    monkeypatch.setattr("custom_components.alarmio_health.coordinator.probe_tls", AsyncMock(return_value=healthy))


def _boom(*_args: object, **_kwargs: object) -> None:
    raise KeyError("secret")


@pytest.mark.parametrize("raise_on", ["call", "await"])
@pytest.mark.parametrize("name", ["alarmio", "tls"])
async def test_async_probe_failure_is_isolated(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, name: str, raise_on: str
) -> None:
    _stub_tls(monkeypatch)
    target = {"alarmio": "probe_alarmio", "tls": "probe_tls"}[name]
    mock_type = MagicMock if raise_on == "call" else AsyncMock
    fake = mock_type(side_effect=KeyError("secret"))
    monkeypatch.setattr(f"custom_components.alarmio_health.coordinator.{target}", fake)
    coordinator = _build(hass, _ok, _snapshot())
    with caplog.at_level(logging.WARNING):
        data = await coordinator._async_update_data()
    _assert_isolated(data, name, caplog)


@pytest.mark.parametrize("name", ["foxace", "stream", "ajax"])
async def test_sync_probe_failure_is_isolated(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _stub_tls(monkeypatch)
    monkeypatch.setattr(f"custom_components.alarmio_health.coordinator.probe_{name}", _boom)
    coordinator = _build(hass, _ok, _snapshot())
    with caplog.at_level(logging.WARNING):
        data = await coordinator._async_update_data()
    _assert_isolated(data, name, caplog)


def _assert_isolated(data: dict, failed: str, caplog: pytest.LogCaptureFixture) -> None:
    assert set(data) == set(PROBES)
    assert data[failed].status is Status.UNKNOWN
    assert data[failed].detail
    for key in ("alarmio", "tls", "foxace", "stream", "ajax"):
        if key != failed:
            assert data[key].status is Status.HEALTHY, key
    assert "KeyError" in caplog.text
    assert "secret" not in caplog.text


async def test_reconnect_observe_failure_keeps_snapshot(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_tls(monkeypatch)
    coordinator = _build(hass, _ok, _snapshot())
    coordinator.reconnects = MagicMock()
    coordinator.reconnects.observe.side_effect = KeyError("secret")
    coordinator.reconnects.count = 0
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            data = await coordinator._async_update_data()
    assert set(data) == set(PROBES)
    for key in ("alarmio", "tls", "foxace", "stream", "ajax"):
        assert data[key].status is Status.HEALTHY, key
    assert caplog.text.count("KeyError") == 1
    assert "secret" not in caplog.text


async def test_coordinator_passes_a_shared_tls_context_and_creates_none_per_cycle(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ssl

    from custom_components.alarmio_health import coordinator as module

    coordinator = _build(hass, _ok, _snapshot())
    contexts: list[object] = []

    async def fake_tls(proxy_url: object, now: object, **kwargs: object) -> ProbeResult:
        contexts.append(kwargs.get("ssl_context"))
        return ProbeResult("tls", Status.HEALTHY, NOW)

    monkeypatch.setattr(module, "probe_tls", fake_tls)
    monkeypatch.setattr(
        ssl, "create_default_context", lambda *a, **k: pytest.fail("a TLS context was created during a cycle")
    )
    await coordinator._async_update_data()
    await coordinator._async_update_data()
    assert len(contexts) == 2
    assert isinstance(contexts[0], ssl.SSLContext)
    assert contexts[0] is contexts[1]


async def test_coordinator_receives_config_entry_explicitly(hass: HomeAssistant) -> None:
    """Current HA wants config_entry passed to DataUpdateCoordinator rather than read from a ContextVar."""
    http = httpx.AsyncClient(transport=httpx.MockTransport(_ok))
    entry = MagicMock()
    entry.options = {}
    coordinator = AlarmioHealthCoordinator(
        hass, entry, http, MagicMock(), IncidentTracker(), MagicMock(), HeartbeatClient(http)
    )
    assert coordinator.config_entry is entry


def _alarmio_sequence(monkeypatch: pytest.MonkeyPatch, statuses: list[Status]) -> None:
    results = [ProbeResult("alarmio", s, NOW, 1500.0 if s is Status.DEGRADED else 300.0,
                           "Alarmio is slow (1500 ms)." if s is Status.DEGRADED else "") for s in statuses]
    monkeypatch.setattr(
        "custom_components.alarmio_health.coordinator.probe_alarmio", AsyncMock(side_effect=results)
    )


async def _alarmio_statuses(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, seq: list[Status]) -> list[Status]:
    _stub_tls(monkeypatch)
    _alarmio_sequence(monkeypatch, seq)
    coordinator = _build(hass, _ok, _snapshot())
    return [(await coordinator._async_update_data())["alarmio"].status for _ in seq]


@pytest.mark.parametrize(
    ("seq", "expected"),
    [
        ([Status.DEGRADED], [Status.HEALTHY]),  # one slow reading, including the very first, is not judged
        ([Status.DEGRADED, Status.DEGRADED], [Status.HEALTHY, Status.DEGRADED]),
        ([Status.DEGRADED, Status.DEGRADED, Status.DEGRADED], [Status.HEALTHY, Status.DEGRADED, Status.DEGRADED]),
        (
            [Status.DEGRADED, Status.HEALTHY, Status.DEGRADED],  # slow, good, slow: the good reading resets
            [Status.HEALTHY, Status.HEALTHY, Status.HEALTHY],
        ),
        ([Status.DEGRADED, Status.DOWN, Status.DEGRADED], [Status.HEALTHY, Status.DOWN, Status.HEALTHY]),
        ([Status.DOWN], [Status.DOWN]),  # an outage is never debounced
        ([Status.UNKNOWN, Status.DEGRADED], [Status.UNKNOWN, Status.HEALTHY]),
    ],
)
async def test_slow_alarmio_needs_two_readings_in_a_row(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, seq: list[Status], expected: list[Status]
) -> None:
    assert await _alarmio_statuses(hass, monkeypatch, seq) == expected


async def test_a_single_slow_reading_keeps_its_latency_and_has_no_warning_text(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_tls(monkeypatch)
    _alarmio_sequence(monkeypatch, [Status.DEGRADED])
    result = (await _build(hass, _ok, _snapshot())._async_update_data())["alarmio"]
    assert (result.status, result.latency_ms, result.detail) == (Status.HEALTHY, 1500.0, "")


def _exchange(reply, status=200, downgraded=False):
    return Exchange(status, reply, StageTimings(), 0.1, downgraded)


async def test_a_subscription_block_in_the_reply_is_kept_and_persisted(hass: HomeAssistant) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    coordinator.subscription_store = MagicMock()
    block = {"state": "active", "expires_on": "2026-12-14", "ends_on": "2026-12-17", "days_left": 12}
    coordinator.heartbeat.last_exchange = _exchange({"ok": True, "subscription": block})
    coordinator._observe_subscription()
    assert coordinator.subscription.info is not None and coordinator.subscription.info.state == "active"
    coordinator.subscription_store.async_delay_save.assert_called_once()
    coordinator._observe_subscription()
    coordinator.subscription_store.async_delay_save.assert_called_once()  # an unchanged block is not saved again


@pytest.mark.parametrize(
    "exchange",
    [None, _exchange({"ok": True}), _exchange({"ok": True, "subscription": {"state": "nonsense"}}),
     _exchange(None, status=401), _exchange({"ok": True, "subscription": {"state": "active"}}, downgraded=True),
     _exchange({"ok": True, "subscription": {"state": "active"}}, status=202)],
)
async def test_no_usable_block_changes_nothing(hass: HomeAssistant, exchange) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    coordinator.heartbeat.last_exchange = exchange
    coordinator._observe_subscription()
    assert coordinator.subscription.info is None


async def test_a_rejected_session_after_the_last_day_reads_as_ended(hass: HomeAssistant, monkeypatch) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    coordinator.subscription.observe(
        {"state": "active", "expires_on": "2026-11-20", "ends_on": "2026-11-23", "days_left": 3}
    )
    monkeypatch.setattr(
        "custom_components.alarmio_health.coordinator.dt_util.utcnow", lambda: datetime(2026, 12, 2, 9, tzinfo=UTC)
    )
    monkeypatch.setattr(type(coordinator.heartbeat), "rejected", property(lambda self: True))
    assert coordinator.subscription_view().state == "ended"
    monkeypatch.setattr(type(coordinator.heartbeat), "rejected", property(lambda self: False))
    assert coordinator.subscription_view().state == "unknown"


async def test_the_subscription_never_changes_the_probe_results(hass: HomeAssistant) -> None:
    coordinator = _build(hass, _ok, _snapshot())
    before = await coordinator._async_update_data()
    coordinator.subscription.observe(
        {"state": "grace", "expires_on": "2026-12-01", "ends_on": "2026-12-04", "days_left": -1}
    )
    after = await coordinator._async_update_data()
    assert {k: v.status for k, v in before.items()} == {k: v.status for k, v in after.items()}


async def test_the_block_from_this_cycles_heartbeat_is_kept_in_the_same_cycle(hass: HomeAssistant) -> None:
    """Observed AFTER the heartbeat is sent: observing before it would always read the previous cycle's reply."""
    block = {"state": "active", "expires_on": "2099-01-10", "ends_on": "2099-01-13", "days_left": 9999}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "subscription": block})

    coordinator = _build(hass, handler, _snapshot())
    await coordinator._async_update_data()
    assert coordinator.subscription.info is not None and coordinator.subscription.info.state == "active"


def _faulty_snapshot() -> FoxaceSnapshot:
    return FoxaceSnapshot(
        installed=True, version="0.39.0", version_tested=True, proxy_mode=True, proxy_url="https://a.test",
        update_ok=True, seconds_since_update=10.0, sse_connected=True, armed=False,
        devices=(
            DeviceHealth("Garage door", True, 1, 90, 2, "D1", "H1"),
            DeviceHealth("Fine", True, 0, 90, 2, "D2", "H1"),
        ),
    )


def _with_user(coordinator: AlarmioHealthCoordinator) -> AlarmioHealthCoordinator:
    coordinator.adapter.user_id.return_value = "U1"
    return coordinator


async def test_a_faulty_device_is_named_with_its_reason(hass: HomeAssistant) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user/U1/hubs/H1/devices/D1":
            return httpx.Response(200, json={"malfunctions": ["TAMPER_OPEN"]})
        return httpx.Response(200, json={"ok": True})

    coordinator = _with_user(_build(hass, handler, _faulty_snapshot()))
    await coordinator._async_update_data()
    assert [(m.name, m.count, m.details) for m in coordinator.malfunctions] == [("Garage door", 1, ("Tamper open",))]


async def test_the_device_is_still_named_when_the_reason_cannot_be_fetched(hass: HomeAssistant) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/user/"):
            return httpx.Response(500)
        return httpx.Response(200, json={"ok": True})

    coordinator = _with_user(_build(hass, handler, _faulty_snapshot()))
    await coordinator._async_update_data()
    assert [(m.name, m.count, m.details) for m in coordinator.malfunctions] == [("Garage door", 1, ())]


async def test_no_faulty_devices_means_nothing_to_report_and_no_lookups(hass: HomeAssistant) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={"ok": True})

    coordinator = _with_user(_build(hass, handler, _snapshot()))
    await coordinator._async_update_data()
    assert coordinator.malfunctions == ()
    assert not any(p.startswith("/api/user/") for p in paths)


async def test_device_names_never_reach_the_server_unless_diagnostics_are_on(hass: HomeAssistant) -> None:
    bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/heartbeat":
            bodies.append(request.content.decode())
        if request.url.path == "/api/user/U1/hubs/H1/devices/D1":
            return httpx.Response(200, json={"malfunctions": ["TAMPER_OPEN"]})
        return httpx.Response(200, json={"ok": True})

    coordinator = _with_user(_build(hass, handler, _faulty_snapshot()))
    await coordinator._async_update_data()
    assert bodies and "Garage" not in bodies[-1] and "Tamper" not in bodies[-1]


async def test_a_lookup_failure_never_breaks_the_probe_cycle(hass: HomeAssistant) -> None:
    coordinator = _with_user(_build(hass, _ok, _faulty_snapshot()))
    coordinator.malfunction_fetcher.details = AsyncMock(side_effect=RuntimeError("boom"))
    data = await coordinator._async_update_data()
    assert set(data) == set(PROBES)
    assert [(m.name, m.count) for m in coordinator.malfunctions] == [("Garage door", 1)]
