# Experimental humidifier endpoints

Contracts were recovered from NomaIQ Android **6.9.1 (167)** and the pinned
`ayla_iot_unofficial` **1.5.0** client. They are **not live-verified**. Examples
describe SDK serialization/parsing, not captured responses or guaranteed required
fields. These features stay together in one experimental draft PR pending tests.

Base APK SHA-256: `69ad9c2a09e40150da5ae81ec770d322236375d3d61d1dcd453afca2bb6d4dfe`.
All 13 base DEX files were searched. JADX reported 91 errors across 44,818 classes;
the relevant endpoint/model methods were recovered. Native, language, and density
split APKs were not inspected.

## Headers and host

The SDK sends over HTTPS:

```http
Authorization: auth_token <access_token>
Accept: application/json
Content-Type: application/json
```

Content type applies to JSON bodies; aiohttp supplies it for `json=...`.
Authentication reuses the integration's access token and refresh flow; this is
**not Bearer authentication**. These API calls add no app secret, password,
cookie, or body signature. The secret belongs to the separate login request.
Datapoint writes additionally send `x-ayla-source: Mobile`; trigger/app creation
does not. The implementation preserves this distinction.

The SDK also sends an Android-specific `User-Agent` and `Connection: Keep-Alive`.
The integration uses aiohttp transport defaults. Static evidence cannot prove
which headers the server requires, including whether those Android defaults
matter. No live header-removal comparison has been performed.

Hosts are `https://ads-field.aylanetworks.com` and, for EU accounts,
`https://ads-eu.aylanetworks.com`, selected by the existing client.

SDK evidence: `AylaAPIRequest.getHeaders/getBodyContentType`,
`AylaSessionManager.getAuthHeaderValue`, `AylaJsonRequest.getBody`,
`AylaProperty.createDatapointCloud`. `AylaNetworks` configures Gson with
`LOWER_CASE_WITH_UNDERSCORES`, excluding fields without `@Expose`.

## Filter replacement reset

`POST /apiv1/dsns/{dsn}/properties/filter_replace/datapoints.json`

Request:

```json
{"datapoint":{"value":1}}
```

The SDK parses a single wrapper, for example:

```json
{"datapoint":{"value":1,"id":"example-id","created_at":"example-timestamp"}}
```

The model also exposes `updated_at`, `created_at_from_device`, `echo`, `metadata`,
`ack_status`, `ack_message`, and `acked_at`. The actual returned field set and
acknowledgement behavior remain unverified. A successful write does not prove the
device cleared `change_filter`.

Evidence: `HumidifierRepository.changeFilterProperty` writes integer **1**;
`InstructionViewPagerViewModel.replaceFilterProperty` calls it after the filter
instructions. `AylaProperty.createDatapointEndpoint/createDatapointPayload` and
`AylaDatapoint.Wrapper` define the wire format.

The **Reset filter** configuration button is disabled by default and only offered
for AY028MHU1 devices reporting writable boolean/integer `filter_replace`.
Enable it in the entity registry and press it only after replacing the physical
filter. It checks HTTP status and the response wrapper, then refreshes properties
without optimistically clearing the alert. No inverse operation is established.

## Alert trigger

`POST /apiv1/dsns/{dsn}/properties/{property}/triggers.json`

Humidifier alert properties are `change_filter` and `water_runout`. The app's
production path creates active `compare_absolute` triggers with `base_type`,
`compare_type`, `value` (a **string**), and `device_nickname`. Exact rule values
depend on the selected notification.

The contract test deliberately creates an **inactive** `on_change` trigger,
another type declared by the SDK:

```json
{"trigger":{"active":false,"base_type":"boolean","trigger_type":"on_change","device_nickname":"Home Assistant endpoint test"}}
```

`base_type` comes from the actual device property. Expected response shape:

```json
{"trigger":{"key":123,"active":false,"base_type":"boolean","trigger_type":"on_change"}}
```

Other model fields: `compare_type`, `value`, `period`, `property_nickname`,
`device_nickname`, `retrieved_at`, `triggered_at`. Presence is not guaranteed.
The test requires a positive integer `key` for cleanup and explicit boolean
`active: false` before attaching anything.

Readback uses **GET**, no body, on the same path, parsing
`[{"trigger":{...}}]`. Cleanup uses **DELETE**, no body, on
`/apiv1/triggers/{key}.json`. The SDK ignores the DELETE response body.

Evidence: `AylaProperty.createTrigger/fetchTriggers/deleteTrigger`,
`AylaPropertyTrigger.TriggerType/Wrapper`,
`NotificationRepository.createPropertyTrigger`, and the packaged
`supported_devices_info_prod.json` entries for `ultra-humidifier` and
`ultra-humidifier-dhp`.

## Notification delivery app

`POST /apiv1/triggers/{trigger_key}/trigger_apps.json`

An FCM target configured without optional sound/metadata serializes as:

```json
{"trigger_app":{"name":"push_android_fcm","param1":"<registration_id>","param2":"<ayla_application_id>","param3":"Home Assistant endpoint test","registration_id":"<registration_id>","application_id":"<ayla_application_id>","message":"Home Assistant endpoint test"}}
```

`param1/2/3` are assigned by `AylaPropertyTriggerApp.toJSON`. The duplicate named
fields are inherited exposed fields from `AylaServiceApp`. Optional `push_sound`,
`push_mdata` and other exposed fields serialize when populated. The legacy API
uses `push_android_fcm`, distinct from the newer notification API's `push_fcm`.

Expected response shape:

```json
{"trigger_app":{"key":456,"name":"push_android_fcm","param1":"<registration_id>","param2":"<ayla_application_id>","param3":"Home Assistant endpoint test"}}
```

Additional fields are not guaranteed. The test requires a positive integer key.
An Ayla application ID must match the supplied FCM registration; it is not an
Android package name. Creating this record does not make Home Assistant a NomaIQ
FCM receiver.

Readback uses **GET**, no body, on the same path, parsing
`[{"trigger_app":{...}}]`. Cleanup uses **DELETE**, no body, on
`/apiv1/trigger_apps/{key}.json`; an empty successful response is accepted.

Evidence: `AylaPropertyTrigger.createApp/fetchApps/deleteApp`,
`AylaPropertyTriggerApp.toJSON/populateFields/Wrapper`,
`AylaServiceApp.configureAsPushFCM/NotificationType`, and
`NotificationRepository.createPropertyNotificationApp`.

## Explicit contract test action

Run **NomaIQ: Test humidifier notification endpoints** in Developer Tools →
Actions and request a response. A trigger-only check needs no push credentials:

```yaml
action: nomaiq.test_humidifier_notifications
data:
  device: <Home Assistant device registry ID>
  property: change_filter
```

Supply both `registration_id` and `application_id` to also test the app endpoint.
Leave both out to skip it. No account token/password belongs in these fields.
FCM registrations are sensitive: **service inputs may remain in HA traces or
history**, even though the returned result contains only field names/booleans.
Review traces before sharing them.

The action creates fresh inactive records, reads them back, and attempts app then
trigger deletion in `finally`. It never reuses, enables, or deletes existing
subscriptions. Example result (field names vary):

```json
{"trigger_fields":["active","base_type","key","trigger_type"],"trigger_readback":true,"notification_app_tested":false,"cleanup_complete":true}
```

Success checks HTTP contracts and DELETE success, **not** push delivery, device
acknowledgement, production rules, or independently confirmed deletion propagation.
No always-on cloud subscriptions, polling sensors, or notification toggles are
added before live validation. Existing alert binary sensors remain authoritative.

The implementation accepts HTTP 2xx; exact success codes and error-body formats
remain unverified. It rejects other statuses without exposing server bodies.
Cleanup failures report IDs requiring manual cleanup. If creation times out or
returns no usable key, a server record may exist without a client-known ID;
inspect subscriptions before retrying. Trigger deletion is still attempted if
app creation fails, but cascading deletion is not assumed.

## Timer/refill boundary and validation

The APK contains 120/240/480-minute handlers for `timer`, but the humidifier
fragment dispatcher has no `timer` case (confirmed with simple-mode decompilation).
Neither `timer_setting` nor `refill_timer` appears as an exact DEX string. These
handlers do not establish mappings for the actual device properties. No timer or
refill writes are added. Mist output (1/3/7), temperature (1/2), and `night_mode`
Dim/Bright (1/0) mappings are corroborated.

With the pinned Ayla client and `voluptuous` installed, run:

```sh
python -m unittest discover -s tests -v
```

Tests use the real client's authentication/header merging with a fake HTTP
transport. They check contracts, parsing, and failure cleanup without contacting
Ayla. They do not prove server-required headers or live acceptance of payloads.
