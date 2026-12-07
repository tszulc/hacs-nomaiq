"""Exercise service registration and device selection with small HA doubles."""

import importlib.util
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import voluptuous as vol
from test_availability import coordinator_module

ROOT = Path(__file__).resolve().parents[1] / "custom_components/nomaiq"


class ConfigEntry:
    def __class_getitem__(cls, item):
        return cls


def load_setup(registry):
    name = "nomaiq_service_test"
    helpers = ModuleType("homeassistant.helpers")
    helpers.config_validation = SimpleNamespace(string=str)
    helpers.device_registry = SimpleNamespace(async_get=lambda hass: registry)
    dependencies = {
        "homeassistant.config_entries": SimpleNamespace(ConfigEntry=ConfigEntry),
        "homeassistant.const": SimpleNamespace(
            CONF_PASSWORD="password",
            CONF_USERNAME="username",
            Platform=SimpleNamespace(
                **{
                    key: key.lower()
                    for key in (
                        "LIGHT",
                        "COVER",
                        "HUMIDIFIER",
                        "SELECT",
                        "SWITCH",
                        "SENSOR",
                        "BINARY_SENSOR",
                        "BUTTON",
                    )
                }
            ),
        ),
        "homeassistant.core": SimpleNamespace(
            HomeAssistant=object,
            ServiceCall=object,
            SupportsResponse=SimpleNamespace(ONLY="only"),
        ),
        "homeassistant.exceptions": SimpleNamespace(
            ConfigEntryAuthFailed=RuntimeError,
            ConfigEntryNotReady=RuntimeError,
            ServiceValidationError=ValueError,
        ),
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.aiohttp_client": SimpleNamespace(async_get_clientsession=Mock()),
        "homeassistant.util": SimpleNamespace(
            dt=SimpleNamespace(utcnow=lambda: datetime.now(timezone.utc))
        ),
        f"{name}.coordinator": coordinator_module,
    }
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**dependencies, name: module}):
        spec.loader.exec_module(module)
    return module


class ServiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.registry = Mock()
        self.registry.async_get.return_value = SimpleNamespace(identifiers={("nomaiq", "dsn")})
        self.module = load_setup(self.registry)
        self.device = SimpleNamespace(
            device_model_number="AY028MHU1",
            name="Humidifier",
            properties_full={"change_filter": {"value": 0}},
            async_update=AsyncMock(),
        )
        self.coordinator = SimpleNamespace(
            device=Mock(return_value=self.device),
            api=object(),
            snapshots=[],
        )
        self.hass = SimpleNamespace(
            services=SimpleNamespace(async_register=Mock()),
            config_entries=SimpleNamespace(
                async_entries=Mock(
                    return_value=[SimpleNamespace(), SimpleNamespace(runtime_data=self.coordinator)]
                )
            ),
        )
        await self.module.async_setup(self.hass, {})
        self.services = {
            call.args[1]: (call.args[2], call.kwargs)
            for call in self.hass.services.async_register.call_args_list
        }

    async def test_registers_response_only_action_and_preserves_capture(self):
        handler, options = self.services["test_humidifier_notifications"]
        self.assertEqual(options["supports_response"], "only")
        with self.assertRaises(vol.Invalid):
            options["schema"]({"device": "registry-id", "property": "power_switch"})
        data = options["schema"]({"device": "registry-id", "property": "change_filter"})
        with patch.object(self.module, "async_test_notifications", new_callable=AsyncMock) as probe:
            probe.return_value = {"cleanup_complete": True}
            self.assertEqual(await handler(SimpleNamespace(data=data)), {"cleanup_complete": True})
            probe.assert_awaited_once_with(
                self.coordinator.api, self.device, "change_filter", None, None
            )
        capture, _ = self.services["capture_state"]
        await capture(
            SimpleNamespace(data={"device": "registry-id", "description": "Before reset"})
        )
        self.device.async_update.assert_awaited_once()
        self.assertEqual(self.coordinator.snapshots[0]["description"], "Before reset")

    async def test_rejects_unrelated_registry_devices_and_wrong_models(self):
        handler, _ = self.services["test_humidifier_notifications"]
        call = SimpleNamespace(data={"device": "registry-id", "property": "change_filter"})
        self.registry.async_get.return_value = None
        with self.assertRaisesRegex(ValueError, "Select a Noma IQ device"):
            await handler(call)
        self.registry.async_get.return_value = SimpleNamespace(identifiers={("nomaiq", "dsn")})
        self.device.device_model_number = "AY028MHA1"
        with self.assertRaisesRegex(ValueError, "humidifier"):
            await handler(call)
        self.coordinator.device.return_value = None
        with self.assertRaisesRegex(ValueError, "not loaded"):
            await handler(call)


if __name__ == "__main__":
    unittest.main()
