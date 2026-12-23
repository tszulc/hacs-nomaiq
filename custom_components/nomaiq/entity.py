"""Shared access to the latest Ayla device object."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from aiohttp import ClientError, ClientTimeout

import ayla_iot_unofficial.device

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import NomaIQDataUpdateCoordinator


class UnconfirmedWrite(HomeAssistantError):
    """Ayla may have received the request before the connection failed."""


class NomaIQEntity(CoordinatorEntity[NomaIQDataUpdateCoordinator]):
    """An entity whose availability follows the device's cloud connection."""

    def __init__(
        self,
        coordinator: NomaIQDataUpdateCoordinator,
        device: ayla_iot_unofficial.device.Device,
    ) -> None:
        super().__init__(coordinator)
        self._serial = device.serial_number
        metadata: dict[str, Any] = {}
        # Ayla 1.5.0 only exposes the MAC through private Device attributes.
        mac = coordinator.mac_addresses.get(self._serial)
        if isinstance(mac, str):
            mac = format_mac(mac)
            if re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac) and mac not in (
                "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"
            ):
                metadata["connections"] = {(CONNECTION_NETWORK_MAC, mac)}
        version = device.properties_full.get("version", {}).get("value")
        if isinstance(version, str) and version:
            metadata["sw_version"] = version
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._serial)},
            serial_number=self._serial,
            name=device.name,
            model=device.device_model_number,
            **metadata,
        )

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.is_device_available(self._serial)

    async def _async_write(self, name: str, value: str | int) -> None:
        """Ayla 1.5.0's property setter ignores HTTP errors."""
        device = self.coordinator.device(self._serial)
        prop = device.properties_full.get(name, {}) if device else {}
        if prop.get("read_only") is not False:
            raise ServiceValidationError(f"Device property {name} is not writable")
        api = self.coordinator.api
        endpoint = device.set_property_endpoint(quote(prop.get("name") or name, safe=""))
        try:
            async with await api.async_request(
                "POST", endpoint, json={"datapoint": {"value": value}},
                timeout=ClientTimeout(total=api.timeout),
            ) as response:
                if response.status >= 500 or response.status == 408:
                    raise UnconfirmedWrite(f"Could not confirm {name} (HTTP {response.status})")
                if not 200 <= response.status < 300:
                    raise HomeAssistantError(f"Ayla rejected {name} (HTTP {response.status})")
        except (ClientError, OSError, TimeoutError, ayla_iot_unofficial.AylaError) as err:
            raise UnconfirmedWrite(f"Could not confirm {name}. Check device state.") from err


class NomaIQPropertyEntity(NomaIQEntity):
    """A device property that survives replacement objects during polling."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: NomaIQDataUpdateCoordinator,
        device: ayla_iot_unofficial.device.Device,
        property_name: str,
        label: str | None,
    ) -> None:
        super().__init__(coordinator, device)
        self._property_name = property_name
        self._attr_name = label
        self._attr_unique_id = f"nomaiq_{property_name}_{self._serial}"

    def _value(self) -> Any:
        device = self.coordinator.device(self._serial)
        if device is None or self._property_name not in device.properties_full:
            return None
        return device.get_property_value(self._property_name)

    async def _async_set_value(self, value: int) -> None:
        await self._async_write(self._property_name, value)
        await self.coordinator.async_request_refresh()
