"""Status and latency sensors."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AlarmioHealthEntry
from .const import PROBE_TITLES, PROBES
from .coordinator import AlarmioHealthCoordinator
from .entity import MAX_DETAIL_LENGTH, HealthEntity
from .models import Status

MAX_LISTED_DEVICES = 20


async def async_setup_entry(
    hass: HomeAssistant, entry: AlarmioHealthEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up one status sensor per probe plus the Alarmio latency sensor."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [StatusSensor(coordinator, entry.entry_id, p) for p in PROBES]
    entities.append(LatencySensor(coordinator, entry.entry_id))
    entities.append(SubscriptionSensor(coordinator, entry.entry_id))
    entities.append(MalfunctionsSensor(coordinator, entry.entry_id))
    async_add_entities(entities)


DEPRECATED_FOXACE_TEXT = (
    "Will be removed in a later version. Use the Gateway, Internet connection, Alarmio and Ajax cloud sensors."
)


class StatusSensor(HealthEntity, SensorEntity):
    """Health status of one probe."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [s.value for s in Status]

    def __init__(self, coordinator: AlarmioHealthCoordinator, entry_id: str, probe: str) -> None:
        """Create the status sensor for a probe."""
        super().__init__(coordinator, entry_id)
        self._probe = probe
        self._attr_unique_id = f"{entry_id}_{probe}_status"
        self._attr_name = PROBE_TITLES[probe]

    @property
    def native_value(self) -> str | None:
        """Return the probe status, or None when there is no data."""
        result = self._result(self._probe)
        return result.status.value if result else None

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Return the (length-bounded) probe detail; the foXaCe sensor also carries a deprecation note."""
        result = self._result(self._probe)
        attrs = {"detail": result.detail[:MAX_DETAIL_LENGTH]} if result else {}
        if self._probe == "foxace":
            attrs["deprecated"] = DEPRECATED_FOXACE_TEXT
        return attrs


class LatencySensor(HealthEntity, SensorEntity):
    """Round-trip time to the Alarmio proxy."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_name = "Alarmio latency"

    def __init__(self, coordinator: AlarmioHealthCoordinator, entry_id: str) -> None:
        """Create the latency sensor."""
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_alarmio_latency"

    @property
    def native_value(self) -> float | None:
        """Return the latency in ms (1 decimal), or None when unknown."""
        result = self._result("alarmio")
        return round(result.latency_ms, 1) if result and result.latency_ms is not None else None


class SubscriptionSensor(HealthEntity, SensorEntity):
    """The Alarmio subscription state: for automations ("notify me when it is expiring") and the panel."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["unknown", "trial", "active", "expiring", "grace", "ended"]
    _attr_name = "Alarmio subscription"

    def __init__(self, coordinator: AlarmioHealthCoordinator, entry_id: str) -> None:
        """Create the subscription sensor."""
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_subscription"

    @property
    def native_value(self) -> str:
        """The state today: unknown until the server has reported one."""
        return self.coordinator.subscription_view().state

    @property
    def extra_state_attributes(self) -> dict[str, str | int | None]:
        """The sentence the panel shows, and the dates, so automations can use them."""
        view = self.coordinator.subscription_view()
        return {
            "detail": view.text[:MAX_DETAIL_LENGTH],
            "expires_on": view.expires_on.isoformat() if view.expires_on else None,
            "ends_on": view.ends_on.isoformat() if view.ends_on else None,
            "days_left": view.days_left,
        }


class MalfunctionsSensor(HealthEntity, SensorEntity):
    """How many Ajax devices report a malfunction, and which ones: for dashboards and automations.

    The names and reasons stay inside Home Assistant. They are never put in a probe detail, because probe details
    are sent to Alarmio on every heartbeat and device names are only shared when diagnostics sharing is on.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "devices"
    _attr_name = "Ajax malfunctions"

    def __init__(self, coordinator: AlarmioHealthCoordinator, entry_id: str) -> None:
        """Create the malfunctions sensor."""
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_ajax_malfunctions"

    @property
    def native_value(self) -> int | None:
        """Faulty devices now; None (unknown) until foXaCe has reported devices, never a false zero."""
        return len(self.coordinator.malfunctions) if self.coordinator.malfunctions_known else None

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Each faulty device with its reasons, and one bounded sentence for notifications."""
        entries = self.coordinator.malfunctions
        devices = [
            {"name": e.name, "malfunctions": e.count, "details": list(e.details)} for e in entries[:MAX_LISTED_DEVICES]
        ]
        parts = [f"{e.name}: {', '.join(e.details) if e.details else 'reason not given'}" for e in entries]
        summary = "; ".join(parts) if parts else "No device malfunctions."
        return {"devices": devices, "summary": summary[:MAX_DETAIL_LENGTH]}
