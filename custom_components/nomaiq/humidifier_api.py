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
