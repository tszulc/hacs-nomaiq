"""Availability regressions using small HA/Ayla doubles, without installing HA."""

import asyncio
from datetime import timedelta
import importlib.util
import logging
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


ROOT = Path(__file__).resolve().parents[1] / "custom_components/nomaiq"


class Coordinator:
    """Only the coordinator framework behavior used by this integration."""

    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, logger, *, update_interval, **kwargs):
        self.hass = hass
        self.logger = logger
        self.update_interval = update_interval
        self.data = None
        self.last_update_success = True


class CoordinatorEntity:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, coordinator):
        self.coordinator = coordinator

    @property
    def available(self):
        return self.coordinator.last_update_success


class Device:
    def __init__(self, api, raw, europe=False):
        self.serial_number = raw["dsn"]
        self.name = raw["product_name"]
        self.oem_model_number = "humid"
        self.device_model_number = "AY028MHU1"
        self.properties_full = {}
        self.async_update = AsyncMock()

    def get_property_value(self, name):
        return self.properties_full.get(name, {}).get("value")


def load_modules():
    """Load integration modules without running config-entry setup."""
    package = ModuleType("nomaiq_availability_test")
    package.__path__ = [str(ROOT)]
    package.NomaIQConfigEntry = object
    ayla = ModuleType("ayla_iot_unofficial")
    ayla.device = SimpleNamespace(Device=Device)
    ayla.AylaApi = object
    ayla.AylaAuthExpiringError = type("AylaAuthExpiringError", (Exception,), {})
    ayla.AylaAuthError = type("AylaAuthError", (Exception,), {})
    ayla.AylaNotAuthedError = type("AylaNotAuthedError", (Exception,), {})
    dependencies = {
        package.__name__: package,
        "ayla_iot_unofficial": ayla,
        "ayla_iot_unofficial.device": ayla.device,
        "homeassistant.core": SimpleNamespace(HomeAssistant=object),
        "homeassistant.exceptions": SimpleNamespace(
            ConfigEntryAuthFailed=PermissionError,
            ServiceValidationError=ValueError, HomeAssistantError=RuntimeError
        ),
        "homeassistant.components.button": SimpleNamespace(ButtonEntity=object),
        "homeassistant.const": SimpleNamespace(EntityCategory=SimpleNamespace(CONFIG="config")),
        "homeassistant.helpers.device_registry": SimpleNamespace(
            DeviceInfo=SimpleNamespace, CONNECTION_NETWORK_MAC="mac",
            format_mac=lambda mac: ":".join(mac[i:i + 2] for i in range(0, 12, 2)).lower()
            if len(mac) == 12 else mac.replace("-", ":").lower(),
        ),
        "homeassistant.helpers.update_coordinator": SimpleNamespace(
            DataUpdateCoordinator=Coordinator,
            CoordinatorEntity=CoordinatorEntity,
            UpdateFailed=RuntimeError,
        ),
    }
    loaded = []
    with patch.dict(sys.modules, dependencies):
        for name in ("const", "coordinator", "entity", "diagnostics", "button"):
            fullname = f"{package.__name__}.{name}"
            spec = importlib.util.spec_from_file_location(fullname, ROOT / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[fullname] = module
            spec.loader.exec_module(module)
            loaded.append(module)
    return loaded[1:]


coordinator_module, entity_module, diagnostics, button_module = load_modules()


class AvailabilityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.raw = [
            {"dsn": "living", "product_name": "Living room", "connection_status": "Offline",
             "connected_at": "2026-11-20T10:00:00Z"},
            {"dsn": "bedroom", "product_name": "Bedroom", "connection_status": "Online"},
        ]
        self.api = SimpleNamespace(
            check_auth=Mock(), async_refresh_auth=AsyncMock(), europe=False,
            async_list_devices=AsyncMock(side_effect=lambda: self.raw),
        )
        self.coordinator = coordinator_module.NomaIQDataUpdateCoordinator(
            SimpleNamespace(loop=asyncio.get_running_loop()), logging.getLogger(__name__),
            timedelta(seconds=30), self.api,
        )

    async def refresh(self):
        self.coordinator.data = await self.coordinator._async_update_data()

    def entity(self, serial):
        return entity_module.NomaIQPropertyEntity(
            self.coordinator, self.coordinator.device(serial), "power_switch", None
        )

    async def test_offline_device_with_cached_properties_is_unavailable(self):
        await self.refresh()
        self.coordinator.device("living").properties_full = {"power_switch": {"value": 0}}
        self.assertFalse(self.entity("living").available)
        self.assertTrue(self.entity("bedroom").available)
        self.api.async_list_devices.assert_awaited_once()

    async def test_filter_button_requires_a_supported_writable_input(self):
        await self.refresh()
        for model, prop, expected in (
            ("AY028MHU1", {}, 0),
            ("AY028MHU1", {"base_type": "string", "read_only": False}, 0),
            ("AY028MHU1", {"base_type": "boolean"}, 0),
            ("AY028MHU1", {"base_type": "boolean", "read_only": True}, 0),
            ("AY028MHU1", {"base_type": "boolean", "read_only": False}, 1),
            ("AY028MHU1", {"base_type": "integer", "read_only": False}, 1),
            ("AY028MHA1", {"base_type": "boolean", "read_only": False}, 0),
        ):
            device = self.coordinator.device("living")
            device.device_model_number = model
            device.properties_full = {"filter_replace": prop}
            self.coordinator.data = [device]
            add = Mock()
            await button_module.async_setup_entry(
                None, SimpleNamespace(runtime_data=self.coordinator), add
            )
            entities = add.call_args.args[0]
            self.assertEqual(len(entities), expected)
            if entities:
                self.assertFalse(entities[0]._attr_entity_registry_enabled_default)
                self.assertFalse(entities[0].available)

    async def test_filter_button_uses_latest_device_and_refreshes_after_press(self):
        await self.refresh()
        button = button_module.NomaIQFilterResetButton(
            self.coordinator, self.coordinator.device("living"), "filter_replace", "Reset filter"
        )
        await self.refresh()
        current = self.coordinator.device("living")
        self.coordinator.async_request_refresh = AsyncMock()
        with patch.object(button_module, "async_reset_filter", new_callable=AsyncMock) as reset:
            await button.async_press()
            reset.assert_awaited_once_with(self.api, current)
        self.coordinator.async_request_refresh.assert_awaited_once()

    async def test_filter_button_reports_failure_without_refresh_or_optimistic_state(self):
        await self.refresh()
        button = button_module.NomaIQFilterResetButton(
            self.coordinator, self.coordinator.device("living"), "filter_replace", "Reset filter"
        )
        self.coordinator.async_request_refresh = AsyncMock()
        with patch.object(button_module, "async_reset_filter", new_callable=AsyncMock) as reset:
            reset.side_effect = ValueError("HTTP 403")
            with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                await button.async_press()
        self.coordinator.async_request_refresh.assert_not_awaited()

    async def test_device_registry_has_mac_and_descriptive_metadata(self):
        self.raw[0]["mac"] = "AABBCCDDEEFF"
        await self.refresh()
        device = self.coordinator.device("living")
        device.properties_full["version"] = {"value": "1.2.3"}
        info = self.entity("living")._attr_device_info
        self.assertEqual(info.identifiers, {("nomaiq", "living")})
        self.assertEqual(info.connections, {("mac", "aa:bb:cc:dd:ee:ff")})
        self.assertEqual(info.serial_number, "living")
        self.assertEqual(info.model, "AY028MHU1")
        self.assertEqual(info.sw_version, "1.2.3")
        self.assertEqual(info, entity_module.NomaIQEntity(
            self.coordinator, device
        )._attr_device_info)

    async def test_missing_or_invalid_mac_omits_connection_but_keeps_firmware(self):
        for mac in (None, "", "invalid", "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", 123):
            with self.subTest(mac=mac):
                self.raw[0]["mac"] = mac
                await self.refresh()
                device = self.coordinator.device("living")
                device.properties_full["version"] = {"value": "1.2.3"}
                info = self.entity("living")._attr_device_info
                self.assertFalse(hasattr(info, "connections"))
                self.assertEqual(info.sw_version, "1.2.3")

    async def test_missing_or_invalid_version_is_omitted(self):
        await self.refresh()
        properties = self.coordinator.device("living").properties_full
        for version in ({}, {"value": ""}, {"value": 123}):
            with self.subTest(version=version):
                properties["version"] = version
                self.assertFalse(hasattr(self.entity("living")._attr_device_info, "sw_version"))

    async def test_mac_formats_and_replacement_devices(self):
        for mac in ("AABBCCDDEEFF", "AA:BB:CC:DD:EE:FF", "AA-BB-CC-DD-EE-FF"):
            with self.subTest(mac=mac):
                self.raw[0]["mac"] = mac
                await self.refresh()
                self.assertEqual(self.entity("living")._attr_device_info.connections,
                                 {("mac", "aa:bb:cc:dd:ee:ff")})

    async def test_existing_entity_recovers_and_follows_replacement_objects(self):
        await self.refresh()
        entity = self.entity("living")
        for status, expected in [("online", True), ("OFFLINE", False),
                                 ("Polling Online", True), (None, True)]:
            with self.subTest(status=status):
                self.raw[0]["connection_status"] = status
                await self.refresh()
                self.assertEqual(entity.available, expected)
        self.raw[0].pop("connection_status")
        await self.refresh()
        self.assertTrue(entity.available)
        self.coordinator.last_update_success = False
        self.assertFalse(entity.available)
        self.coordinator.last_update_success = True
        self.raw.pop(0)
        await self.refresh()
        self.assertFalse(entity.available)

    async def test_missing_write_permission_blocks_property_update(self):
        await self.refresh()
        device = self.coordinator.device("bedroom")
        device.properties_full = {"power_switch": {"value": 0}}
        device.async_set_property_value = AsyncMock()
        self.coordinator.async_request_refresh = AsyncMock()
        with self.assertRaisesRegex(ValueError, "not writable"):
            await self.entity("bedroom")._async_set_value(1)
        device.async_set_property_value.assert_not_awaited()
        self.coordinator.async_request_refresh.assert_not_awaited()

    async def test_fast_polling_until_last_transition_ends(self):
        coord = self.coordinator
        coord.set_device_transition_state("living", True)
        coord.set_device_transition_state("bedroom", True)
        coord.set_device_transition_state("living", False)
        self.assertEqual(
            coord.update_interval.total_seconds(), coordinator_module.TRANSITION_UPDATE_INTERVAL
        )
        coord.set_device_transition_state("bedroom", False)
        self.assertEqual(
            coord.update_interval.total_seconds(), coordinator_module.NORMAL_UPDATE_INTERVAL
        )

    async def test_full_poll_at_exact_deadline_during_transition(self):
        clock = Mock()
        self.coordinator.hass.loop = clock
        clock.time.return_value = 100
        await self.refresh()
        self.coordinator.set_device_transition_state("bedroom", True)
        clock.time.return_value += coordinator_module.NORMAL_UPDATE_INTERVAL
        await self.refresh()
        self.coordinator.device("living").async_update.assert_awaited_once()

    async def test_transition_poll_refreshes_connection_without_losing_properties(self):
        await self.refresh()
        old = self.coordinator.device("living")
        old.properties_full = {"power_switch": {"value": 0}}
        self.coordinator.set_device_transition_state("bedroom", True)
        self.raw[0]["connection_status"] = "Online"
        await self.refresh()
        self.assertEqual(self.coordinator.device("living").properties_full, old.properties_full)
        self.coordinator.device("living").async_update.assert_not_awaited()
        self.assertTrue(self.entity("living").available)

    async def test_diagnostics_keep_latest_100_captures(self):
        await self.refresh()
        self.coordinator.snapshots.extend({"id": i} for i in range(101))
        result = await diagnostics.async_get_config_entry_diagnostics(
            None, SimpleNamespace(runtime_data=self.coordinator)
        )
        self.assertEqual(result["captured_states"], [{"id": i} for i in range(1, 101)])

    async def test_diagnostics_include_connection_fields_without_serials(self):
        self.raw[0]["mac"] = "AABBCCDDEEFF"
        await self.refresh()
        result = await diagnostics.async_get_config_entry_diagnostics(
            None, SimpleNamespace(runtime_data=self.coordinator)
        )
        living = result["devices"][0]
        self.assertEqual(living["connection_status"], "Offline")
        self.assertEqual(living["connected_at"], "2026-11-20T10:00:00Z")
        self.assertNotIn("dsn", living)
        self.assertNotIn("serial_number", living)
        self.assertNotIn("mac", living)
        self.assertNotIn("AABBCCDDEEFF", str(result))

    async def test_failed_poll_does_not_publish_partial_connection_info(self):
        self.raw[0]["mac"] = "AABBCCDDEEFF"
        await self.refresh()
        self.raw[0]["connection_status"] = "Online"
        self.raw[0]["mac"] = "112233445566"
        self.api.async_list_devices.side_effect = OSError("Cloud unavailable")
        with self.assertRaisesRegex(RuntimeError, "Cloud unavailable"):
            await self.refresh()
        self.assertEqual(
            self.coordinator.connection_info["living"]["connection_status"], "Offline"
        )
        self.assertEqual(self.coordinator.mac_addresses["living"], "AABBCCDDEEFF")


if __name__ == "__main__":
    unittest.main()
