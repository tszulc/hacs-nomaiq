"""Exercise the integration against installed HA and Ayla with no network."""

import asyncio
from datetime import timedelta
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import ayla_iot_unofficial as ayla
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from custom_components.nomaiq import async_unload_entry, config_flow
from homeassistant.exceptions import ServiceValidationError
from custom_components.nomaiq.cover import NomaIQGarageDoorOpenerEntity
from custom_components.nomaiq.select import NomaIQDehumidifierFanSpeedEntity
from custom_components.nomaiq.switch import NomaIQSwitchEntity, async_setup_entry
from custom_components.nomaiq.coordinator import NomaIQDataUpdateCoordinator


class ReliabilityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = Mock(europe=False, async_list_devices=AsyncMock(return_value=[]))
        self.coord = NomaIQDataUpdateCoordinator(
            SimpleNamespace(loop=asyncio.get_running_loop()),
            logging.getLogger("custom_components.nomaiq"), timedelta(seconds=30), self.api,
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

    async def test_switch_and_fan_keep_registry_metadata(self):
        device = Mock(serial_number="plug", device_model_number="model",
                      properties_full={"version": {"value": "1.0"}})
        self.coord.mac_addresses["plug"] = "112233445566"
        for entity in (NomaIQSwitchEntity(self.coord, device, "outlet1", {}),
                       NomaIQDehumidifierFanSpeedEntity(self.coord, device)):
            self.assertEqual(entity.device_info, DeviceInfo(
                identifiers={("nomaiq", "plug")},
                serial_number="plug",
                name=device.name,
                model="model",
                sw_version="1.0",
                connections={("mac", "11:22:33:44:55:66")},
            ))

    async def test_switch_only_predicts_state_after_accepted_write(self):
        device = Mock(serial_number="plug", properties_full={
            "outlet1": {"name": "Outlet1", "read_only": False}
        })
        device.get_property_value.return_value = 0
        self.coord.data = [device]
        self.coord.async_request_refresh = AsyncMock()
        switch = NomaIQSwitchEntity(self.coord, device, "outlet1", {})
        switch.async_write_ha_state = Mock()
        response = AsyncMock(status=403)
        response.__aenter__.return_value = response
        self.api.async_request = AsyncMock(return_value=response)
        with self.assertRaisesRegex(HomeAssistantError, "403"):
            await switch.async_turn_on()
        self.assertFalse(switch.is_on)
        switch.async_write_ha_state.assert_not_called()
        self.coord.async_request_refresh.assert_not_awaited()
        response.status = 201
        await switch.async_turn_on()
        self.assertTrue(switch.is_on)
        device.set_property_endpoint.assert_called_with("Outlet1")
        self.assertEqual(self.api.async_request.call_args.kwargs["json"],
                         {"datapoint": {"value": 1}})
        self.coord.async_request_refresh.assert_awaited_once()

    async def test_missing_network_fields_and_isolated_device_failure(self):
        self.api.async_list_devices.return_value = [
            dict(dsn=serial, key=1, product_name=serial, oem_model="plug-2")
            for serial in ("first", "second")
        ]
        async_update = AsyncMock(side_effect=[None, None, TimeoutError(), None, None, None])
        with patch.object(ayla.device.Device, "async_update", async_update):
            self.coord.data = await self.coord._async_update_data()
            first, second = self.coord.data
            with self.assertLogs("custom_components.nomaiq", level="WARNING"):
                self.coord.data = await self.coord._async_update_data()
            self.assertIs(self.coord.device("first"), first)
            self.assertFalse(self.coord.is_device_available("first"))
            self.assertIsNot(self.coord.device("second"), second)
            self.assertTrue(self.coord.is_device_available("second"))
            self.coord.data = await self.coord._async_update_data()
            self.assertTrue(self.coord.is_device_available("first"))

    def make_door(self, status):
        device = Mock(serial_number="door", properties_full={})
        self.api.async_list_devices.return_value = [{"dsn": "door"}]
        device.async_update = AsyncMock()
        device.get_property_value.return_value = status
        self.coord.data = [device]
        self.coord.async_refresh = AsyncMock()
        door = NomaIQGarageDoorOpenerEntity(self.coord, device)
        door._async_write = AsyncMock()
        return door

    async def test_door_ignores_redundant_and_rejects_unsafe_toggles(self):
        for status in ("closed", "opened", "opening", "closing", "stopped", None):
            door = self.make_door(status)
            if status in (None, "stopped"):
                self.assertIsNone(door.state)
            for command, target in [(door.async_open_cover, "opened"),
                                    (door.async_close_cover, "closed"),
                                    (door.async_stop_cover, "stop")]:
                if target == status:
                    await command()
                elif (status in ("opening", "closing") and target != "stop"
                      or status in ("closed", "opened") and target == "stop"
                      or status in (None, "stopped")):
                    with self.assertRaises(ServiceValidationError):
                        await command()
            door._async_write.assert_not_awaited()

    async def test_door_checks_fresh_status_and_blocks_duplicate_toggle(self):
        door = self.make_door("closed")
        device = self.coord.data[0]

        async def refresh():
            device.get_property_value.return_value = "opened"

        device.async_update.side_effect = refresh
        plug = Mock(serial_number="plug", async_update=AsyncMock())
        self.coord.data.append(plug)
        await door.async_open_cover()
        door._async_write.assert_not_awaited()
        await door.async_close_cover()
        plug.async_update.assert_not_awaited()
        self.coord.async_refresh.assert_awaited_once()
        device.async_update.assert_awaited()

        self.assertEqual(self.coord.update_interval.total_seconds(), 2)
        with self.assertRaises(ServiceValidationError):
            await door.async_close_cover()
        door._async_write.assert_awaited_once()
        self.assertEqual(door._async_write.call_args.args[0], "door_toggle")

    async def test_stop_only_while_moving_and_rejected_write_keeps_normal_polling(self):
        door = self.make_door("opening")
        door._async_write.side_effect = HomeAssistantError()
        with self.assertRaises(HomeAssistantError):
            await door.async_stop_cover()
        self.assertEqual(self.coord.update_interval.total_seconds(), 30)
        door._async_write.side_effect = None
        await door.async_stop_cover()
        self.assertEqual(self.coord.update_interval.total_seconds(), 2)

    async def test_transition_handles_lag_completion_removal_and_outage(self):
        clock = self.coord.hass.loop = Mock()
        clock.time.return_value = 100
        self.api.async_list_devices.return_value = [
            dict(dsn="door", key=1, product_name="garage", oem_model="gdo")
        ]
        self.coord.set_device_transition_state("door", True, "closed")
        with patch.object(ayla.device.Device, "async_update", AsyncMock()), patch.object(
            ayla.device.Device, "get_property_value", side_effect=["closed", "opened"]
        ):
            self.coord.data = await self.coord._async_update_data()
            self.assertEqual(self.coord.update_interval.total_seconds(), 2)
            self.coord.data = await self.coord._async_update_data()
            self.assertEqual(self.coord.update_interval.total_seconds(), 30)
        self.coord.set_device_transition_state("door", True)
        self.api.async_list_devices.return_value = []
        await self.coord._async_update_data()
        self.assertEqual(self.coord.update_interval.total_seconds(), 30)
        self.coord.set_device_transition_state("door", True)
        clock.time.return_value += 90
        self.api.async_list_devices.side_effect = TimeoutError()
        from homeassistant.helpers.update_coordinator import UpdateFailed
        with self.assertRaises(UpdateFailed):
            await self.coord._async_update_data()
        self.assertEqual(self.coord.update_interval.total_seconds(), 30)

    async def test_first_poll_failure_discovers_recovered_switch_once(self):
        self.api.async_list_devices.return_value = [
            dict(dsn=serial, key=1, product_name=serial, oem_model="plug-2")
            for serial in ("early", "late")
        ]

        async def update(device):
            if device.serial_number == "late":
                if self.coord.data is None:
                    raise TimeoutError()
                if self.coord.device("late") is None:
                    return  # First retry returns an empty property list.
            device.properties_full["outlet1"] = {"base_type": "boolean", "read_only": False}

        added = []
        entry = Mock(runtime_data=self.coord)
        with patch.object(ayla.device.Device, "async_update", update):
            with self.assertLogs("custom_components.nomaiq", level="WARNING"):
                self.coord.data = await self.coord._async_update_data()
            await async_setup_entry(None, entry, lambda new, **kw: added.extend(new))
            self.assertEqual(len(added), 1)
            self.coord.data = await self.coord._async_update_data()
            self.coord.async_update_listeners()
            self.assertEqual(len(added), 1)
            for _ in range(2):
                self.coord.data = await self.coord._async_update_data()
                self.coord.async_update_listeners()
        self.assertEqual([e.unique_id for e in added],
                         ["nomaiq_switch_early_outlet1", "nomaiq_switch_late_outlet1"])
        entry.async_on_unload.call_args.args[0]()

    async def test_offline_or_unreachable_door_never_toggles(self):
        door = self.make_door("opened")
        self.api.async_list_devices.return_value = [{"dsn": "door", "connection_status": "Offline"}]
        with self.assertRaises(ServiceValidationError):
            await door.async_close_cover()
        self.api.async_list_devices.return_value = [{"dsn": "door"}]
        self.coord.data[0].async_update.side_effect = TimeoutError()
        with self.assertRaises(HomeAssistantError):
            await door.async_close_cover()
        door._async_write.assert_not_awaited()

    async def test_timeout_after_toggle_blocks_retry_while_position_lags(self):
        door = self.make_door("opened")
        del door._async_write
        self.coord.data[0].properties_full["door_toggle"] = {"read_only": False}
        self.api.async_request = AsyncMock(side_effect=TimeoutError())
        with self.assertRaisesRegex(HomeAssistantError, "Could not confirm"):
            await door.async_close_cover()
        self.coord.async_refresh.assert_awaited_once()
        self.assertEqual(self.coord.update_interval.total_seconds(), 2)
        with self.assertRaisesRegex(ServiceValidationError, "previous garage command"):
            await door.async_close_cover()
        self.api.async_request.assert_awaited_once()

    async def test_transition_expires_without_scheduled_poll(self):
        clock = self.coord.hass.loop = Mock()
        clock.time.return_value = 100
        self.coord.set_device_transition_state("door", True, "opened")
        clock.time.return_value = 189
        self.assertTrue(self.coord.command_pending("door", "opened"))
        clock.time.return_value = 190
        self.assertFalse(self.coord.command_pending("door", "opened"))
        self.assertEqual(self.coord.update_interval.total_seconds(), 30)

    async def test_stale_poll_cannot_clear_newer_stop(self):
        self.coord.set_device_transition_state("door", True, "closed")
        self.api.async_list_devices.return_value = [
            dict(dsn="door", key=1, product_name="garage", oem_model="gdo")
        ]

        async def stale_update(device):
            self.coord.set_device_transition_state("door", True, "opening")
            device.properties_full["door_status"] = {"value": "closed"}

        with patch.object(ayla.device.Device, "async_update", stale_update):
            await self.coord._async_update_data()
        self.assertTrue(self.coord.command_pending("door", "opening"))
        self.assertEqual(self.coord.update_interval.total_seconds(), 2)

    async def test_cancelled_toggle_starts_refresh_without_swallowing_cancellation(self):
        door = self.make_door("opened")
        door.hass = Mock(async_create_task=asyncio.create_task)
        door._async_write.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await door.async_close_cover()
        await asyncio.sleep(0)
        self.coord.async_refresh.assert_awaited_once()
        self.assertTrue(self.coord.command_pending("door", "opened"))

    async def test_disappearing_door_stops_fast_polling_but_keeps_retry_guard(self):
        self.coord.set_device_transition_state("door", True, "opened")
        self.coord.data = await self.coord._async_update_data()
        self.assertEqual(self.coord.update_interval.total_seconds(), 30)
        self.api.async_list_devices.return_value = [
            dict(dsn="door", key=1, product_name="garage", oem_model="gdo")
        ]
        with patch.object(ayla.device.Device, "async_update", AsyncMock()), patch.object(
            ayla.device.Device, "get_property_value", side_effect=["opened", "closed"]
        ):
            self.coord.data = await self.coord._async_update_data()
            self.assertTrue(self.coord.command_pending("door", "opened"))
            self.coord.data = await self.coord._async_update_data()
            self.assertFalse(self.coord.command_pending("door", "opened"))
