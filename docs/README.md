# tripit-py3 docs

## TripIt API v1 schemas

Three XSD files defining the wire contract this library implements:

- `tripit-api-obj-v1.xsd` — every object type (Trip, AirObject, LodgingObject,
  Profile, PointsProgram, etc.). 74 complex types, ~1300 lines. This is the
  authoritative source for the pydantic models under `src/tripit/models/`.
- `tripit-api-req-v1.xsd` — request envelope. Defines what shapes you can POST
  to `/v1/create` and `/v1/replace/<entity>/id/<id>`.
- `tripit-api-res-v1.xsd` — response envelope, including `Error[]` / `Warning[]`
  and pagination fields (`page_num`, `page_size`, `max_page`).

These are copies of the TripIt-published schemas; treat them as read-only. They
are also shipped inside the package (`src/tripit/schemas/`) so the client can
validate generated `<Request>` payloads at runtime. The models bind directly to
these XSDs with `pydantic-xml`.

**Strict by design.** Parsing is strict (`extra="forbid"`): any element or
attribute not in the XSD raises rather than being silently dropped.

TripIt emits a handful of fields that are **not in the published XSD**. These
were discovered by running strict parsing against the live API and are now
modelled explicitly (so they parse) and tagged `EXTENSION` in the code
(`Annotated[T, EXTENSION]`, see `src/tripit/models/_base.py`):

- `AirSegment` → `Emissions` (`<co2>`)
- `UserSettings` → `AppleFoundationModel` (`<is_opted_in>`)
- `Trip` → `is_trip_owner_inner_circle_sharer`
- `Response` → `total_items`

Extension fields are read, and kept by `to_xml()`, but they are **left out of
`<Request>` payloads**: the request XSD rejects them, so echoing them back would
make an object fetched from the API unusable for `replace_*`.

Anything *else* not in the schema still fails loudly — that's the point: new
drift surfaces immediately instead of being absorbed.
`tests/fixtures/xml/air_with_unknown_element.xml` pins that rejection behavior.

**Empty values.** An empty *optional* element (`<display_name/>`) reads as
`None`. An empty *required* `xs:string` (`<screen_name/>`) is schema-valid and
reads as `""`; those fields are typed `RequiredStr`, which also writes the
element back when it is empty.

## Coverage & intentional exclusions

Every **trip-data** complexType in `tripit-api-obj-v1.xsd` (65 of 74) has a
typed model. The remaining 9 are **collaboration / request-action** shapes — not
trip data — and are deliberately unmodelled. The client exposes no operation
that sends them, so there is nothing to type:

- `Invitation`, `TripInvitations` — invite people to a trip.
- `TripShare`, `TravelGroupTripShare` — share a trip, or share with a travel group.
- `ConnectionRequest` — request a network connection.
- `TripItemShare`, `EmailMessage` — share a single item / email it.
- `EmailAddresses`, `Addresses` — request-only list containers used only by the
  types above.

`Response`, `Error`, and `Warning` from `tripit-api-res-v1.xsd` are modelled in
`envelope.py`. The split is enforced by
`tests/test_real_fixtures.py::test_every_trip_data_type_is_modeled`.

## Conformance tests & known deviations

Three test modules keep the models honest against the XSDs. All of them are
driven by the schemas themselves (`tests/xsd_support.py` parses the XSDs and
generates instances from them), so they follow the XSDs when those change.

- `tests/test_xsd_conformance.py` — compares every complexType with its model
  **field by field**: element and attribute names, `minOccurs`/`maxOccurs`,
  Python type, and element order for `xs:sequence` types. Also checks that the
  enums mirror the XSD enumerations, and tests the auditor against deliberately
  broken models.
- `tests/test_xsd_roundtrip.py` — generates schema-valid documents (every
  element of every type; required-only; required strings empty), parses them,
  and asserts they serialize back to a schema-valid document with no value lost
  or changed — for the whole `Response`, for each type on its own, and for each
  `<Request>` payload.
- `tests/test_xsd_edge_cases.py` — alternative lexical forms, empty values,
  strictness, and what the write path does with falsy and invalid values.

Where the models differ from the XSD **on purpose**, the difference is pinned by
a test, so a new one fails CI. The first three are exact sets in
`test_xsd_conformance.py`; the last two are behaviour tests in
`test_xsd_edge_cases.py`:

- **Extensions** — the four out-of-schema fields listed above.
- **IDs are strings.** Integer-typed IDs (`id`, `trip_id`, `partner_agency_id`,
  …) are modelled as opaque `str`. `FlightStatus.flight_status` (an integer
  code) is `str` too, and `ImageData.content` stays base64 text rather than
  `bytes`.
- **`minOccurs="1"` is not enforced** on wrapper/segment lists (they may be
  empty) or on `ImageData`'s two children. Reads are lenient; on writes the
  request XSD validation still rejects a missing required child.
- **Patterns and enumerations are not enforced by the models** (UUIDs, airport
  and airline codes, `detail_type_code`, …): the fields are plain `str` and the
  enums in `models/enums.py` are constants for callers. The request XSD
  validation in `build_request_xml` is the gate on writes.
- **String values are stripped** of surrounding whitespace
  (`str_strip_whitespace=True`).

Known gaps — schema-valid input the models don't handle yet — are marked
`xfail(strict=True)`, so they show in the test summary and fail the day they
start passing:

- `xs:date` with a timezone suffix (`2025-07-24Z`) and `xs:time` `24:00:00` are
  rejected.
- `SeatTrackerCriteria` and `SeatTrackerSubscriptionMatches` are an
  `xs:choice maxOccurs="unbounded"`, which lets any child repeat; their scalar
  fields reject a repeat.
- A required child element that is present but empty (`<Segment/>`,
  `<DepartureDateTime/>`) is dropped on serialization, leaving the parent
  without the element the XSD requires.

TripIt's published API documentation lives at
<https://tripit.github.io/api/doc/v1/>. Note TripIt implements OAuth **Core
1.0**, not 1.0a (callback on the authorize redirect; no `oauth_verifier`).
