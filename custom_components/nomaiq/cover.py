"""Platform for cover integration."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import ayla_iot_unofficial
import ayla_iot_unofficial.device

from homeassistant.components.cover import (
    CoverEntity,
    CoverDeviceClass,
    CoverEntityFeature,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NomaIQConfigEntry
from .coordinator import NomaIQDataUpdateCoordinator
from .entity import NomaIQEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NomaIQConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Noma IQ Cover platform."""
    coordinator: NomaIQDataUpdateCoordinator = entry.runtime_data

    def add_devices(devices):
        for device in devices:
            if device.oem_model_number == "gdo":
                # Garage Door Opener
                async_add_entities(
                    [NomaIQGarageDoorOpenerEntity(coordinator, device)],
                    update_before_add=False,
                )

    coordinator.setup_devices(entry, add_devices)


class NomaIQGarageDoorOpenerEntity(NomaIQEntity, CoverEntity):
    """Representation of a NomaIQ Garage Door Opener."""

    def __init__(
        self,
        coordinator: NomaIQDataUpdateCoordinator,
        device: ayla_iot_unofficial.device.Device,
    ) -> None:
        """Initialize a NomaIQ Garage Door Opener."""
        super().__init__(coordinator, device)
        self._command_lock = asyncio.Lock()
        self._attr_device_class = CoverDeviceClass.GARAGE
        self._attr_supported_features = (
            CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        )
        self._attr_name = device.name
        self._attr_unique_id = f"nomaiq_cover_{device.serial_number}"

    def _get_door_status(self) -> str | None:
        """Get the current door status."""
        device = self.coordinator.device(self._serial)
        return device.get_property_value("door_status") if device else None

    @property
    def is_closed(self) -> bool | None:
        """Return True if door is closed."""
        door_status = self._get_door_status()
        if door_status not in ("closed", "opened", "opening", "closing"):
            return None
        return door_status == "closed"

    @property
    def is_closing(self) -> bool | None:
        """Return True if door is closing."""
        door_status = self._get_door_status()
        return door_status == "closing"

    @property
    def is_opening(self) -> bool | None:
        """Return True if door is opening."""
        door_status = self._get_door_status()
        return door_status == "opening"

    async def _async_toggle(self, target: str) -> None:
        """Only send a toggle when its effect is known."""
        async with self._command_lock:
            await self.coordinator.async_refresh_door(self._serial)
            status = self._get_door_status()
            if not self.available or status not in ("closed", "opened", "opening", "closing"):
                raise ServiceValidationError("Cannot confirm the garage door position")
            if status == target:
                return
            moving = status in ("opening", "closing")
            if moving != (target == "stop"):
                raise ServiceValidationError("Command is invalid for the current door position")
            if self.coordinator.command_pending(self._serial, status):
                raise ServiceValidationError("Waiting for the previous garage command")
            await self._async_write("door_toggle", str(int(time.time())))
            self.coordinator.set_device_transition_state(self._serial, True, status)
            await self.coordinator.async_refresh()

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._async_toggle("opened")

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._async_toggle("closed")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self._async_toggle("stop")
