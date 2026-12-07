"""Contract and failure-path checks using the pinned Ayla client, without network."""

import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import ayla_iot_unofficial

ROOT = Path(__file__).resolve().parents[1] / "custom_components/nomaiq"
spec = importlib.util.spec_from_file_location("humidifier_api_test", ROOT / "humidifier_api.py")
api_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api_module)

TRIGGER = {"key": 17, "active": False, "trigger_type": "on_change", "base_type": "boolean"}
APP = {"key": 23, "name": "push_android_fcm", "param1": "private-registration"}


class Response:
    def __init__(self, body=None, status=200):
        self.body = body
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self):
        if self.status == 204:
            raise AssertionError("DELETE responses have no JSON body")
        return self.body


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class HumidifierAPITest(unittest.IsolatedAsyncioTestCase):
    def make_api(self, responses, europe=False):
        session = Session(responses)
        api = ayla_iot_unofficial.new_ayla_api(
            "test-user", "test-password", "test-app", "test-secret", session, europe=europe
        )
        api._set_credentials(
            200,
            {
                "access_token": "test-access-token",
                "refresh_token": "test-refresh-token",
                "expires_in": 3600,
            },
        )
        return api, session

    def device(self):
        return SimpleNamespace(
            serial_number="test/dsn",
            properties_full={
                "filter_replace": {"base_type": "boolean", "read_only": False},
                "change_filter": {"base_type": "boolean"},
                "water_runout": {"base_type": "boolean"},
            },
        )

    async def test_filter_reset_headers_payload_and_response(self):
        api, session = self.make_api([Response({"datapoint": {"value": 1, "id": "123"}})])
        result = await api_module.async_reset_filter(api, self.device())
        method, url, kwargs = session.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(
            url,
            "https://ads-field.aylanetworks.com/apiv1/dsns/test%2Fdsn/"
            "properties/filter_replace/datapoints.json",
        )
        self.assertEqual(kwargs["json"], {"datapoint": {"value": 1}})
        self.assertEqual(
            kwargs["headers"],
            {
                "Authorization": "auth_token test-access-token",
                "Accept": "application/json",
                "x-ayla-source": "Mobile",
            },
        )
        self.assertEqual(result["value"], 1)
        self.assertEqual(kwargs["timeout"].total, api.timeout)

    async def test_filter_reset_rejects_missing_or_readonly_input(self):
        for prop in (
            {},
            {"base_type": "boolean"},
            {"base_type": "boolean", "read_only": True},
            {"base_type": "string", "read_only": False},
        ):
            api, session = self.make_api([])
            device = self.device()
            device.properties_full["filter_replace"] = prop
            with self.assertRaises(ValueError):
                await api_module.async_reset_filter(api, device)
            self.assertEqual(session.calls, [])

    async def test_filter_reset_rejects_http_error_or_wrong_wrapper(self):
        for response in (
            Response({"error": "not permitted"}, 403),
            Response({"value": 1}),
            Response({"datapoint": {"value": 0}}),
        ):
            api, _ = self.make_api([response])
            with self.assertRaises(ValueError):
                await api_module.async_reset_filter(api, self.device())

    async def test_notification_roundtrip_with_app_and_empty_cleanup_responses(self):
        api, session = self.make_api(
            [
                Response({"trigger": TRIGGER}),
                Response([{"trigger": {"key": 99, "active": True}}, {"trigger": TRIGGER}]),
                Response({"trigger_app": APP}),
                Response([{"trigger_app": APP}]),
                Response(status=204),
                Response(status=204),
            ],
            europe=True,
        )
        result = await api_module.async_test_notifications(
            api, self.device(), "change_filter", "private-registration", "test-app"
        )
        self.assertEqual(
            [call[0] for call in session.calls], ["POST", "GET", "POST", "GET", "DELETE", "DELETE"]
        )
        self.assertTrue(
            all(
                call[1].startswith("https://ads-eu.aylanetworks.com/apiv1/")
                for call in session.calls
            )
        )
        trigger_body = session.calls[0][2]["json"]["trigger"]
        self.assertIs(trigger_body["active"], False)
        self.assertEqual(trigger_body["trigger_type"], "on_change")
        self.assertEqual(trigger_body["base_type"], "boolean")
        self.assertEqual(
            session.calls[2][2]["json"],
            {
                "trigger_app": {
                    "name": "push_android_fcm",
                    "param1": "private-registration",
                    "param2": "test-app",
                    "param3": "Home Assistant endpoint test",
                    "registration_id": "private-registration",
                    "application_id": "test-app",
                    "message": "Home Assistant endpoint test",
                }
            },
        )
        self.assertTrue(session.calls[-2][1].endswith("/trigger_apps/23.json"))
        self.assertTrue(session.calls[-1][1].endswith("/triggers/17.json"))
        self.assertTrue(result["cleanup_complete"])
        self.assertTrue(result["notification_app_tested"])
        self.assertNotIn("private-registration", json.dumps(result))
        self.assertNotIn("test-access-token", json.dumps(result))

    async def test_trigger_only_probe_needs_no_push_credentials(self):
        api, session = self.make_api(
            [
                Response({"trigger": TRIGGER}),
                Response([{"trigger": TRIGGER}]),
                Response(status=204),
            ]
        )
        result = await api_module.async_test_notifications(api, self.device(), "water_runout")
        self.assertFalse(result["notification_app_tested"])
        self.assertEqual(len(session.calls), 3)

    async def test_validation_prevents_requests(self):
        for property_name, registration, application in (
            ("power_switch", None, None),
            ("change_filter", "registration", None),
            ("change_filter", None, "app"),
            ("change_filter", " ", " "),
        ):
            api, session = self.make_api([])
            with self.assertRaises(ValueError):
                await api_module.async_test_notifications(
                    api, self.device(), property_name, registration, application
                )
            self.assertEqual(session.calls, [])

    async def test_timeout_after_trigger_creation_attempts_cleanup(self):
        api, session = self.make_api(
            [
                Response({"trigger": TRIGGER}),
                TimeoutError("sensitive request URL"),
                Response(status=204),
            ]
        )
        with self.assertRaisesRegex(ValueError, "transport failed") as raised:
            await api_module.async_test_notifications(api, self.device(), "change_filter")
        self.assertNotIn("sensitive", str(raised.exception))
        self.assertEqual(session.calls[-1][0], "DELETE")

    async def test_rejects_active_trigger_and_cleans_it_up_before_attaching_app(self):
        api, session = self.make_api(
            [
                Response({"trigger": {**TRIGGER, "active": True}}),
                Response(status=204),
            ]
        )
        with self.assertRaisesRegex(ValueError, "inactive trigger"):
            await api_module.async_test_notifications(
                api, self.device(), "change_filter", "registration", "app"
            )
        self.assertEqual([call[0] for call in session.calls], ["POST", "DELETE"])

    async def test_failed_app_readback_still_deletes_app_and_trigger(self):
        api, session = self.make_api(
            [
                Response({"trigger": TRIGGER}),
                Response([{"trigger": TRIGGER}]),
                Response({"trigger_app": APP}),
                Response({"error": "secret"}, 500),
                Response(status=204),
                Response(status=204),
            ]
        )
        with self.assertRaisesRegex(ValueError, "HTTP 500"):
            await api_module.async_test_notifications(
                api, self.device(), "change_filter", "registration", "app"
            )
        self.assertEqual([call[0] for call in session.calls[-2:]], ["DELETE", "DELETE"])

    async def test_cleanup_failure_reports_ids_and_still_attempts_trigger_cleanup(self):
        api, session = self.make_api(
            [
                Response({"trigger": TRIGGER}),
                Response([{"trigger": TRIGGER}]),
                Response({"trigger_app": APP}),
                Response([{"trigger_app": APP}]),
                Response(status=500),
                Response(status=500),
            ]
        )
        with self.assertRaisesRegex(ValueError, "notification app 23, inactive trigger 17"):
            await api_module.async_test_notifications(
                api, self.device(), "change_filter", "registration", "app"
            )
        self.assertEqual([call[0] for call in session.calls[-2:]], ["DELETE", "DELETE"])

    async def test_malformed_create_response_requires_manual_inspection(self):
        api, session = self.make_api([Response({"trigger": {"active": False}})])
        with self.assertRaisesRegex(ValueError, "key is needed for cleanup"):
            await api_module.async_test_notifications(api, self.device(), "change_filter")
        self.assertEqual(len(session.calls), 1)

    async def test_refreshes_expiring_auth_before_request(self):
        api, session = self.make_api([Response({"datapoint": {"value": 1}})])
        api.check_auth = unittest.mock.Mock(
            side_effect=[ayla_iot_unofficial.AylaAuthExpiringError(), None]
        )
        api.async_refresh_auth = AsyncMock()
        await api_module.async_reset_filter(api, self.device())
        api.async_refresh_auth.assert_awaited_once()
        self.assertEqual(len(session.calls), 1)


if __name__ == "__main__":
    unittest.main()
