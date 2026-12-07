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

## Validation

Run `python -m unittest discover -s tests -v` with the pinned Ayla client
installed. Tests check request headers, bodies, errors, and filter-button setup
without live writes. Live device acknowledgement remains unverified.
