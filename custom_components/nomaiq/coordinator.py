"""Coordinator for nomaiq."""

from collections import deque
from datetime import timedelta
from typing import Any

from aiohttp import ClientError
import ayla_iot_unofficial

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, NORMAL_UPDATE_INTERVAL, TRANSITION_UPDATE_INTERVAL


TRANSITION_TIMEOUT = 90


def properties_snapshot(device: ayla_iot_unofficial.device.Device) -> dict[str, Any]:
    """Return a JSON-safe copy of a device's property values and metadata."""
    return {
        name: {
            "value": prop.get("value"),
            "base_type": prop.get("base_type"),
            "read_only": prop.get("read_only"),
        }
        for name, prop in device.properties_full.items()
    }


class NomaIQDataUpdateCoordinator(
    DataUpdateCoordinator[list[ayla_iot_unofficial.device.Device]]
):
    """Devices state update handler."""

    def __init__(
        self,
        hass: HomeAssistant,
        logger,
        update_interval: timedelta,
        api: ayla_iot_unofficial.AylaApi,
        config_entry=None,
    ) -> None:
        """Initialize global data updater."""
        self._api = api
        # Deadline and pre-command status. Ayla can echo that status after a write.
        self._pending_commands: dict[str, tuple[float, str | None]] = {}
        self._devices_in_transition: set[str] = set()
        self._last_full_update = 0  # Track when we last did a full update
        self.snapshots: deque[dict[str, Any]] = deque(maxlen=100)
        self.connection_info: dict[str, dict[str, Any]] = {}
        self._failed_devices: set[str] = set()
        self.mac_addresses: dict[str, str | None] = {}

        super().__init__(
            hass,
            logger,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=update_interval,
            update_method=self._async_update_data,
        )

    @property
    def api(self) -> ayla_iot_unofficial.AylaApi:
        """Return the API instance."""
        return self._api

    def setup_devices(self, entry, add_devices) -> None:
        """Discover devices once, including those missing from a partial first poll."""
        ready = [device for device in self.data if device.properties_full]
        pending = self._failed_devices.union(
            device.serial_number for device in self.data if not device.properties_full
        )
        add_devices(ready)
        if not pending:
            return

        def discover_recovered() -> None:
            recovered = [
                device for device in self.data
                if device.serial_number in pending and device.properties_full
            ]
            if recovered:
                add_devices(recovered)
                pending.difference_update(device.serial_number for device in recovered)
                if not pending:
                    unsubscribe()

        unsubscribe = self.async_add_listener(discover_recovered)
        entry.async_on_unload(lambda: unsubscribe() if pending else None)

    def set_device_transition_state(
        self, device_serial: str, in_transition: bool, source: str | None = None
    ) -> None:
        if in_transition:
            deadline = self.hass.loop.time() + TRANSITION_TIMEOUT
            self._pending_commands[device_serial] = (deadline, source)
            self._devices_in_transition.add(device_serial)
        else:
            self._pending_commands.pop(device_serial, None)
            self._devices_in_transition.discard(device_serial)
        self._update_poll_interval()

    def _update_poll_interval(self) -> None:
        interval = (
            TRANSITION_UPDATE_INTERVAL if self._devices_in_transition else NORMAL_UPDATE_INTERVAL
        )
        self.update_interval = timedelta(seconds=interval)

    def command_pending(self, serial: str, status: str) -> bool:
        """Avoid repeating a toggle while Ayla still reports the starting state."""
        pending = self._pending_commands.get(serial)
        if pending is None:
            return False
        if self.hass.loop.time() >= pending[0]:
            self.set_device_transition_state(serial, False)
            return False
        return pending[1] == status

    def device(self, serial: str) -> ayla_iot_unofficial.device.Device | None:
        """Return the latest object for a device, including after a poll replaces it."""
        return next(
            (device for device in self.data or [] if device.serial_number == serial),
            None,
        )

    def is_device_available(self, serial: str) -> bool:
        """Treat an explicit offline status as unavailable, even with cached values."""
        if serial in self._failed_devices:
            return False
        status = self.connection_info.get(serial, {}).get("connection_status")
        return self.device(serial) is not None and (
            not isinstance(status, str) or status.casefold() != "offline"
        )

    async def _async_update_data(self) -> list[ayla_iot_unofficial.device.Device]:
        """Fetch data."""
        for serial, (deadline, _) in list(self._pending_commands.items()):
            if self.hass.loop.time() >= deadline:
                self.set_device_transition_state(serial, False)
        # Only the exact commands pending before this poll can be completed by it.
        transitions = self._pending_commands.copy()
        try:
            try:
                self._api.check_auth()
            except ayla_iot_unofficial.AylaAuthExpiringError:
                await self._api.async_refresh_auth()
            except ayla_iot_unofficial.AylaNotAuthedError:
                await self._api.async_sign_in()

            # The library's async_get_devices() discards connection metadata.
            # Noma IQ platforms use generic property-based devices.
            raw_devices = [raw for raw in await self._api.async_list_devices()
                           if isinstance(raw, dict) and raw.get("dsn")]
            for serial in transitions.keys() - {r["dsn"] for r in raw_devices}:
                if transitions[serial] is self._pending_commands.get(serial):
                    # A transient omission cannot confirm the outcome of a toggle.
                    self._devices_in_transition.discard(serial)
            self._update_poll_interval()
            current_time = self.hass.loop.time()
            is_full_update = (
                not self._devices_in_transition
                or current_time - self._last_full_update >= NORMAL_UPDATE_INTERVAL
            )
            previous = {device.serial_number: device for device in self.data or []}
            devices = []
            failed = set()
            for raw in raw_devices:
                serial = raw["dsn"]
                old = previous.get(serial)
                try:
                    device = ayla_iot_unofficial.device.Device(
                        self._api, {"mac": None, "lan_ip": None, "model": None, **raw},
                        europe=self._api.europe,
                    )
                    if is_full_update or serial in self._pending_commands or not old:
                        await device.async_update()
                    else:
                        device.properties_full = old.properties_full
                        if serial in self._failed_devices:
                            failed.add(serial)
                except (ClientError, OSError, TimeoutError, ValueError, KeyError, TypeError) as err:
                    self.logger.warning("Device refresh failed (%s)", type(err).__name__)
                    failed.add(serial)
                    if old:
                        devices.append(old)
                    continue
                devices.append(device)
                if (serial in transitions
                        and transitions[serial] is self._pending_commands.get(serial)):
                    status = device.get_property_value("door_status")
                    if status in ("opened", "closed") and not self.command_pending(serial, status):
                        self.set_device_transition_state(serial, False)
            if raw_devices and not devices:
                raise UpdateFailed("No device could be loaded")
            if is_full_update:
                self._last_full_update = current_time
            self._failed_devices = failed

        except (ayla_iot_unofficial.AylaAuthError, ayla_iot_unofficial.AylaNotAuthedError) as ex:
            raise ConfigEntryAuthFailed("Ayla authentication failed") from ex
        except Exception as ex:
            raise UpdateFailed(f"Exception on getting states: {ex}") from ex
        else:
            self.mac_addresses = {raw["dsn"]: raw.get("mac") for raw in raw_devices}
            self.connection_info = {
                raw["dsn"]: {
                    "connection_status": raw.get("connection_status"),
                    "connected_at": raw.get("connected_at"),
                }
                for raw in raw_devices
            }
            return devices
