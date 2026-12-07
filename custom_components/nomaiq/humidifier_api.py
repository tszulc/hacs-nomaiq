"""Explicit maintenance writes and opt-in legacy notification contract probes."""

from __future__ import annotations

from urllib.parse import quote

import ayla_iot_unofficial
from aiohttp import ClientError, ClientTimeout


async def _request(api, method, path, body=None):
    """Use the existing session/token, checking status before parsing JSON."""
    try:
        api.check_auth()
    except ayla_iot_unofficial.AylaAuthExpiringError:
        await api.async_refresh_auth()
    base = api.eu_ads_url if api.europe else api.ads_url
    kwargs = {"json": body} if body is not None else {}
    headers = {"Accept": "application/json"}
    if path.endswith("/datapoints.json") and method == "POST":
        headers["x-ayla-source"] = "Mobile"
    try:
        async with await api.async_request(
            method,
            f"{base}/apiv1/{path}",
            headers=headers,
            timeout=ClientTimeout(total=api.timeout),
            **kwargs,
        ) as response:
            # Do not expose response bodies or URLs containing account data in errors.
            if not 200 <= response.status < 300:
                raise ValueError(f"Ayla humidifier {method} failed (HTTP {response.status})")
            return None if method == "DELETE" else await response.json()
    except (ClientError, TimeoutError) as err:
        raise ValueError(
            f"Ayla humidifier {method} transport failed; check cloud state before retrying"
        ) from err


async def async_reset_filter(api, device):
    """Reset only a reported writable input; do not assume the alert clears."""
    prop = device.properties_full.get("filter_replace", {})
    if prop.get("base_type") not in ("boolean", "integer") or prop.get("read_only") is not False:
        raise ValueError("Device does not report a writable filter replacement input")
    path = f"dsns/{quote(device.serial_number, safe='')}/properties/filter_replace/datapoints.json"
    body = await _request(api, "POST", path, {"datapoint": {"value": 1}})
    if not isinstance(body, dict) or not isinstance(body.get("datapoint"), dict):
        raise ValueError("Invalid datapoint response; filter reset may have been applied")
    if body["datapoint"].get("value") != 1:
        raise ValueError("Filter reset value was not confirmed; reset may have been applied")
    return body["datapoint"]


def _record(body, wrapper):
    """Require the SDK's response wrapper and a usable server-assigned key."""
    record = body.get(wrapper) if isinstance(body, dict) else None
    if not isinstance(record, dict) or type(record.get("key")) is not int or record["key"] <= 0:
        raise ValueError(f"Invalid {wrapper} response; a key is needed for cleanup")
    return record


async def async_test_notifications(
    api, device, property_name, registration_id=None, application_id=None
):
    """Create inactive test records, read them back, and remove only those records.

    A successful result checks HTTP contracts, not push delivery. Never enable
    the trigger: the user's existing subscriptions must remain independent.
    """
    if property_name not in ("change_filter", "water_runout"):
        raise ValueError("Select a supported humidifier alert")
    prop = device.properties_full.get(property_name, {})
    if prop.get("base_type") not in ("boolean", "integer"):
        raise ValueError("The selected device does not report this alert")
    if (registration_id is not None or application_id is not None) and not (
        isinstance(registration_id, str)
        and registration_id.strip()
        and isinstance(application_id, str)
        and application_id.strip()
    ):
        raise ValueError("Supply both FCM registration ID and application ID, or neither")

    path = f"dsns/{quote(device.serial_number, safe='')}/properties/{property_name}/triggers.json"
    created = await _request(
        api,
        "POST",
        path,
        {
            "trigger": {
                "active": False,
                "base_type": prop["base_type"],
                "trigger_type": "on_change",
                "device_nickname": "Home Assistant endpoint test",
            }
        },
    )
    trigger = _record(created, "trigger")
    trigger_key = trigger["key"]
    app_key = None
    try:
        if trigger.get("active") is not False:
            raise ValueError("Server did not confirm an inactive trigger")
        triggers = await _request(api, "GET", path)
        if not isinstance(triggers, list) or not any(
            _record(item, "trigger").get("key") == trigger_key
            and item["trigger"].get("active") is False
            for item in triggers
        ):
            raise ValueError("Created inactive trigger was not found on readback")
        result = {
            "trigger_fields": sorted(trigger),
            "trigger_readback": True,
            "notification_app_tested": False,
        }
        if registration_id:
            apps_path = f"triggers/{trigger_key}/trigger_apps.json"
            created_app = await _request(
                api,
                "POST",
                apps_path,
                {
                    "trigger_app": {
                        "name": "push_android_fcm",
                        "param1": registration_id,
                        "param2": application_id,
                        "param3": "Home Assistant endpoint test",
                        "registration_id": registration_id,
                        "application_id": application_id,
                        "message": "Home Assistant endpoint test",
                    }
                },
            )
            app = _record(created_app, "trigger_app")
            app_key = app["key"]
            apps = await _request(api, "GET", apps_path)
            if not isinstance(apps, list) or not any(
                _record(item, "trigger_app")["key"] == app_key for item in apps
            ):
                raise ValueError("Created notification app was not found on readback")
            result.update(notification_app_tested=True, trigger_app_fields=sorted(app))
        return {**result, "cleanup_complete": True}
    finally:
        failed = []
        if app_key is not None:
            try:
                await _request(api, "DELETE", f"trigger_apps/{app_key}.json")
            except Exception:
                failed.append(f"notification app {app_key}")
        try:
            await _request(api, "DELETE", f"triggers/{trigger_key}.json")
        except Exception:
            failed.append(f"inactive trigger {trigger_key}")
        if failed:
            raise ValueError("Manual cleanup required for " + ", ".join(failed))
