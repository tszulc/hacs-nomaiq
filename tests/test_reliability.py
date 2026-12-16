"""Exercise the integration against installed HA and Ayla with no network."""

import asyncio
from datetime import timedelta
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import ayla_iot_unofficial as ayla
from homeassistant.exceptions import ConfigEntryAuthFailed

from custom_components.nomaiq import async_unload_entry, config_flow
from custom_components.nomaiq.coordinator import NomaIQDataUpdateCoordinator


class ReliabilityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = Mock(europe=False, async_list_devices=AsyncMock(return_value=[]))
        self.coord = NomaIQDataUpdateCoordinator(
            SimpleNamespace(loop=asyncio.get_running_loop()),
            logging.getLogger(__name__), timedelta(seconds=30), self.api,
        )

    async def test_login_errors(self):
        for step in (config_flow.NomaIQConfigFlow.async_step_user,
                     config_flow.NomaIQConfigFlow.async_step_reauth):
            for error, expected in [(ayla.AylaAuthError(), "invalid_auth"),
                                    (TimeoutError(), "cannot_connect")]:
                flow = Mock(context={"entry_id": "id"})
                flow.hass.config_entries.async_get_entry.return_value.data = {"username": "u"}
                with patch.object(config_flow, "validate_input", side_effect=error):
                    await step(flow, {"username": "test", "password": "bad"})
                self.assertEqual(flow.async_show_form.call_args.kwargs["errors"],
                                 {"base": expected})

    async def test_expired_session_signs_in_again(self):
        self.api.check_auth.side_effect = ayla.AylaNotAuthedError()
        self.api.async_sign_in = AsyncMock()
        await self.coord._async_update_data()
        self.api.async_sign_in.assert_awaited_once()
        self.api.async_sign_in.side_effect = ayla.AylaAuthError()
        with self.assertRaises(ConfigEntryAuthFailed):
            await self.coord._async_update_data()

    async def test_rejected_device_list_requests_reauthentication(self):
        self.api.async_list_devices.side_effect = ayla.AylaAuthError()
        with self.assertRaises(ConfigEntryAuthFailed):
            await self.coord._async_update_data()

    async def test_unload_during_outage(self):
        hass = Mock()
        unload = hass.config_entries.async_unload_platforms = AsyncMock(return_value=False)
        entry = Mock()
        logout = entry.runtime_data.api.async_sign_out = AsyncMock(side_effect=TimeoutError)
        self.assertFalse(await async_unload_entry(hass, entry))
        logout.assert_not_awaited()
        unload.return_value = True
        with self.assertLogs("custom_components.nomaiq", level="WARNING"):
            self.assertTrue(await async_unload_entry(hass, entry))
        logout.assert_awaited_once()
