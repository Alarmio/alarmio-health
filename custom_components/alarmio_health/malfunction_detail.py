"""Ask Alarmio WHAT is wrong with a device foXaCe reports as faulty.

foXaCe keeps only a count of a device's malfunctions, so the reason has to come from the Alarmio proxy, which passes
Ajax's per-device record through unchanged. We ask only about devices that are already faulty, at most a few per
cycle, and cache the answer. The session token goes to the proxy over https only and is never logged. Never raises.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import quote

import httpx

from .heartbeat import HeartbeatClient
from .malfunctions import describe_malfunctions
from .models import DeviceHealth

_LOGGER = logging.getLogger(__name__)

DEFAULT_TTL_S = 600.0
DEFAULT_RETRY_AFTER_S = 60.0
DEFAULT_MAX_DEVICES = 5
DEFAULT_TIMEOUT_S = 8.0


class MalfunctionDetailFetcher:
    """Per-device malfunction text from the proxy, cached and bounded."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = DEFAULT_TTL_S,
        retry_after: float = DEFAULT_RETRY_AFTER_S,
        max_devices: int = DEFAULT_MAX_DEVICES,
        timeout: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        """Wire the shared HTTP client; nothing here does I/O."""
        self._client = client
        self._clock = clock
        self._ttl = ttl
        self._retry_after = retry_after
        self._max_devices = max_devices
        self._timeout = timeout
        self._cache: dict[str, tuple[float, tuple[str, ...]]] = {}
        self._retry_at: dict[str, float] = {}
        self._logged_shape = False

    async def details(
        self,
        proxy_url: str | None,
        token: str | None,
        user_id: str | None,
        devices: Iterable[DeviceHealth],
    ) -> dict[str, tuple[str, ...]]:
        """Return {device_id: reasons} for faulty devices; () means 'faulty, reason not given'. Never raises."""
        try:
            if not (proxy_url and token and user_id) or not HeartbeatClient._https_ok(proxy_url):  # noqa: SLF001
                return {}
            faulty = [d for d in devices if d.malfunctions > 0 and d.device_id and d.hub_id][: self._max_devices]
            out: dict[str, tuple[str, ...]] = {}
            for device in faulty:
                device_id = device.device_id or ""
                value = await self._one(proxy_url, token, user_id, device_id, device.hub_id or "")
                if value is not None:
                    out[device_id] = value
            return out
        except Exception as err:  # noqa: BLE001 - a diagnostic extra must never break the monitor
            _LOGGER.debug("Malfunction detail lookup failed (%s)", type(err).__name__)
            return {}

    async def _one(
        self, proxy_url: str, token: str, user_id: str, device_id: str, hub_id: str
    ) -> tuple[str, ...] | None:
        now = self._clock()
        cached = self._cache.get(device_id)
        if cached is not None and now - cached[0] < self._ttl:
            return cached[1]
        if now < self._retry_at.get(device_id, 0.0):
            return cached[1] if cached else None
        value = await self._request(proxy_url, token, user_id, device_id, hub_id)
        if value is None:
            self._retry_at[device_id] = now + self._retry_after
            return cached[1] if cached else None
        self._retry_at.pop(device_id, None)
        self._cache[device_id] = (now, value)
        return value

    async def _request(
        self, proxy_url: str, token: str, user_id: str, device_id: str, hub_id: str
    ) -> tuple[str, ...] | None:
        url = (
            f"{proxy_url.rstrip('/')}/api/user/{quote(user_id, safe='')}"
            f"/hubs/{quote(hub_id, safe='')}/devices/{quote(device_id, safe='')}"
        )
        try:
            response = await self._client.get(
                url,
                headers={"X-Session-Token": token},
                timeout=self._timeout,
                follow_redirects=False,  # never carry the session token to another host
            )
            if response.status_code != 200:
                _LOGGER.debug("Malfunction detail: HTTP %s", response.status_code)
                return None
            body = response.json()
        except Exception as err:  # noqa: BLE001 - network, TLS, JSON: all just "no detail this time"
            _LOGGER.debug("Malfunction detail request failed (%s)", type(err).__name__)
            return None
        if not isinstance(body, dict):
            return None
        raw = body.get("malfunctions")
        self._log_shape_once(raw)
        return describe_malfunctions(raw)

    def _log_shape_once(self, raw: Any) -> None:
        """Record the SHAPE (types and key names, never values) of the first non-empty answer, to learn the format."""
        if self._logged_shape or not raw:
            return
        self._logged_shape = True
        if isinstance(raw, list):
            kinds = sorted({type(e).__name__ for e in raw})
            keys = sorted({str(k) for e in raw if isinstance(e, dict) for k in e})
            _LOGGER.info("Alarmio malfunction detail shape: list of %s, keys %s", kinds, keys)
        else:
            _LOGGER.info("Alarmio malfunction detail shape: %s", type(raw).__name__)
