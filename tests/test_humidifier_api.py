"""Contract and failure-path checks using the pinned Ayla client, without network."""

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import ayla_iot_unofficial

ROOT = Path(__file__).resolve().parents[1] / "custom_components/nomaiq"
spec = importlib.util.spec_from_file_location("humidifier_api_test", ROOT / "humidifier_api.py")
api_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api_module)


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

    async def test_http_error_takes_precedence_over_confirmation(self):
        api, _ = self.make_api([Response({"datapoint": {"value": 1}}, 403)])
        with self.assertRaisesRegex(ValueError, "HTTP 403"):
            await api_module.async_reset_filter(api, self.device())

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
