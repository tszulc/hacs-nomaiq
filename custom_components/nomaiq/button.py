"""Explicit maintenance actions for humidifiers."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError

from .device import is_humidifier
from .entity import NomaIQPropertyEntity
from .humidifier_api import async_reset_filter


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Offer filter reset only when the device reports a writable input."""
    coordinator = entry.runtime_data

    def add_devices(devices):
        async_add_entities(
            [
                NomaIQFilterResetButton(coordinator, device, "filter_replace", "Reset filter")
                for device in devices
                if is_humidifier(device)
                and device.properties_full.get("filter_replace", {}).get("base_type")
                in ("boolean", "integer")
                and device.properties_full["filter_replace"].get("read_only") is False
            ]
        )

    coordinator.setup_devices(entry, add_devices)


class NomaIQFilterResetButton(NomaIQPropertyEntity, ButtonEntity):
    """Reset maintenance state after physically replacing the filter."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:air-filter"

    async def async_press(self) -> None:
        device = self.coordinator.device(self._serial)
        if device is None:
            raise HomeAssistantError("Device is not loaded")
        try:
            await async_reset_filter(self.coordinator.api, device)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await self.coordinator.async_request_refresh()
