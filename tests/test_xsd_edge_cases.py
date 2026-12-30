"""Targeted probes where the XSD's rules and pydantic's meet.

The generated-instance tests use one sample value per type; these cover the
corners: alternative lexical forms, empty values, strictness, and what the
write path does with falsy and invalid values.

Every probe that feeds XML to a model first checks the document against the
response XSD, so "the model accepts it" / "the model rejects it" is always a
statement about a document whose schema validity is known.

Known gaps — schema-valid input the models still reject — are `xfail(strict)`:
they show up in the test summary, and the day one is fixed the test fails until
its marker is removed.
"""

import datetime as dt
import math
from collections.abc import Callable
from decimal import Decimal

import pytest
from lxml import etree
from pydantic import ValidationError
from pydantic_xml import element

from tripit.exceptions import TripItValidationError
from tripit.models import (
    AirObject,
    AirSegment,
    Invitees,
    Response,
    Trip,
    TripPurposes,
)
from tripit.models._base import RequiredStr, TripItModel
from tripit.xml import _RESPONSE_XSD, _schema, build_request_xml


def _response(body: str) -> bytes:
    return f"<Response><timestamp>1</timestamp><num_bytes>1</num_bytes>{body}</Response>".encode()


def _is_schema_valid(payload: bytes) -> bool:
    return _schema(_RESPONSE_XSD).validate(etree.fromstring(payload))


def _parse_valid(body: str) -> Response:
    """Parse a document after asserting the response XSD accepts it."""
    payload = _response(body)
    assert _is_schema_valid(payload), "probe is not schema-valid; fix the test"
    return Response.from_xml(payload)


def _trip(inner: str) -> Trip:
    return _parse_valid(f"<Trip>{inner}</Trip>").trips[0]


def _segment(inner: str) -> AirSegment:
    return (
        _parse_valid(f"<AirObject><Segment>{inner}</Segment></AirObject>")
        .air_objects[0]
        .segments[0]
    )


PROFILE = (
    '<Profile ref="P1"><is_client>false</is_client><is_pro>false</is_pro>{screen_name}'
    "<public_display_name>S</public_display_name><profile_url>/u</profile_url></Profile>"
)


# ---------------------------------------------------------------- lexical forms


@pytest.mark.parametrize(("text", "expected"), [("true", True), ("1", True), ("0", False)])
def test_boolean_lexical_forms(text: str, expected: bool) -> None:
    assert _trip(f"<is_private>{text}</is_private>").is_private is expected


@pytest.mark.parametrize("text", ["7", "+7", "007"])
def test_integer_lexical_forms(text: str) -> None:
    assert _trip(f"<last_modified>{text}</last_modified>").last_modified == 7


@pytest.mark.parametrize(
    ("text", "expected"),
    [("+1.50", Decimal("1.50")), (".5", Decimal("0.5")), ("-122.", Decimal("-122"))],
)
def test_decimal_lexical_forms(text: str, expected: Decimal) -> None:
    trip = _trip(f"<PrimaryLocationAddress><latitude>{text}</latitude></PrimaryLocationAddress>")
    assert trip.primary_location_address.latitude == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("08:05:09.123", dt.time(8, 5, 9, 123000)),
        ("08:05:09Z", dt.time(8, 5, 9, tzinfo=dt.UTC)),
        ("08:05:09-07:00", dt.time(8, 5, 9, tzinfo=dt.timezone(dt.timedelta(hours=-7)))),
    ],
)
def test_time_lexical_forms(text: str, expected: dt.time) -> None:
    segment = _segment(f"<StartDateTime><time>{text}</time></StartDateTime>")
    assert segment.start_date_time.time == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2025-07-24T08:05:09", dt.datetime(2025, 7, 24, 8, 5, 9)),
        (
            "2025-07-24T08:05:09.5+02:00",
            dt.datetime(2025, 7, 24, 8, 5, 9, 500000, dt.timezone(dt.timedelta(hours=2))),
        ),
    ],
)
def test_datetime_lexical_forms(text: str, expected: dt.datetime) -> None:
    parsed = _parse_valid(
        "<Error><code>1</code><description>d</description><entity_type>e</entity_type>"
        f"<timestamp>{text}</timestamp></Error>"
    )
    assert parsed.errors[0].timestamp == expected


@pytest.mark.parametrize(
    ("text", "expected"), [("INF", math.inf), ("-INF", -math.inf), ("1E3", 1e3)]
)
def test_double_lexical_forms(text: str, expected: float) -> None:
    parsed = _parse_valid(
        f"<WeatherObject><avg_high_temp_c>{text}</avg_high_temp_c></WeatherObject>"
    )
    assert parsed.weather_objects[0].avg_high_temp_c == expected


def test_double_nan() -> None:
    parsed = _parse_valid("<WeatherObject><avg_high_temp_c>NaN</avg_high_temp_c></WeatherObject>")
    assert math.isnan(parsed.weather_objects[0].avg_high_temp_c)


# ---------------------------------------------------------------- known gaps

_known_gap = pytest.mark.xfail(strict=True, raises=ValidationError)


@_known_gap(reason="xs:date may carry a timezone; pydantic's date parser rejects it")
@pytest.mark.parametrize("text", ["2025-07-24Z", "2025-07-24-07:00"])
def test_known_gap_date_with_timezone(text: str) -> None:
    assert _trip(f"<start_date>{text}</start_date>").start_date == dt.date(2025, 7, 24)


@_known_gap(reason="xs:time allows 24:00:00 (end of day); pydantic's time parser rejects it")
def test_known_gap_time_end_of_day() -> None:
    _segment("<StartDateTime><time>24:00:00</time></StartDateTime>")


@_known_gap(reason='xs:choice maxOccurs="unbounded" lets a child repeat; the field is scalar')
@pytest.mark.parametrize(
    "inner",
    [
        "<SeatTrackerCriteria><qualifier>a</qualifier><qualifier>b</qualifier>"
        "</SeatTrackerCriteria>",
        "<SeatTrackerSubscriptionMatches><num_matches>1</num_matches>"
        "<num_matches>2</num_matches></SeatTrackerSubscriptionMatches>",
    ],
    ids=["SeatTrackerCriteria", "SeatTrackerSubscriptionMatches"],
)
def test_known_gap_repeated_child_of_unbounded_choice(inner: str) -> None:
    _segment(f"<SeatTrackerSubscription>{inner}</SeatTrackerSubscription>")


# ---------------------------------------------------------------- empty values


@pytest.mark.parametrize(
    "screen_name",
    ["<screen_name/>", "<screen_name></screen_name>", "<screen_name>   </screen_name>"],
)
def test_empty_required_string_is_an_empty_string(screen_name: str) -> None:
    """Schema-valid; used to raise "Field required"."""
    profile = _parse_valid(PROFILE.format(screen_name=screen_name)).profiles[0]
    assert profile.screen_name == ""


def test_absent_required_string_is_still_an_error() -> None:
    payload = _response(PROFILE.format(screen_name=""))
    assert not _is_schema_valid(payload)
    with pytest.raises(ValidationError, match="screen_name"):
        Response.from_xml(payload)


def test_empty_required_strings_are_written_back() -> None:
    """A required element must not be dropped by `skip_empty` just for being empty."""
    profile = _parse_valid(PROFILE.format(screen_name="<screen_name/>")).profiles[0]

    request = etree.fromstring(build_request_xml("Profile", profile).encode())

    assert request.find("Profile/screen_name") is not None


def test_empty_optional_elements_read_as_none() -> None:
    trip = _trip("<display_name/><PrimaryLocationAddress/>")

    assert trip.display_name is None
    assert trip.primary_location_address is not None
    assert trip.primary_location_address.model_dump(exclude_none=True) == {}


def test_empty_required_attribute_is_an_empty_string() -> None:
    profile = _parse_valid(
        PROFILE.format(screen_name="<screen_name>s</screen_name>").replace('ref="P1"', 'ref=""')
    ).profiles[0]
    assert profile.ref == ""


def test_string_values_are_stripped() -> None:
    """`str_strip_whitespace=True`: a deliberate deviation from xs:string, pinned."""
    assert _trip("<display_name>  padded  </display_name>").display_name == "padded"


# ---------------------------------------------------------------- strictness


@pytest.mark.parametrize(
    "body",
    [
        '<Trip made_up="1"><id>1</id></Trip>',
        "<Trip><made_up>1</made_up></Trip>",
        "<MadeUp>1</MadeUp>",
        "<Trip><id>1</id><id>2</id></Trip>",
    ],
    ids=["unknown attribute", "unknown element", "unknown top-level element", "repeated scalar"],
)
def test_out_of_schema_content_is_rejected(body: str) -> None:
    payload = _response(body)
    assert not _is_schema_valid(payload)
    with pytest.raises(ValidationError):
        Response.from_xml(payload)


def test_unknown_attribute_on_the_envelope_is_rejected() -> None:
    payload = b'<Response made_up="1"><timestamp>1</timestamp><num_bytes>1</num_bytes></Response>'
    assert not _is_schema_valid(payload)
    with pytest.raises(ValidationError):
        Response.from_xml(payload)


def test_missing_required_attribute_is_rejected() -> None:
    payload = _response(
        "<Trip><TripInvitees><Invitee><is_read_only>true</is_read_only>"
        "<is_traveler>true</is_traveler></Invitee></TripInvitees></Trip>"
    )
    assert not _is_schema_valid(payload)
    with pytest.raises(ValidationError, match="profile_ref"):
        Response.from_xml(payload)


# ---------------------------------------------------------------- write path


def test_false_is_written_not_skipped() -> None:
    xml = build_request_xml("Trip", Trip(display_name="T", is_private=False))
    assert "<is_private>false</is_private>" in xml


def test_empty_wrapper_is_not_written() -> None:
    """`<TripInvitees/>` would be schema-invalid: the XSD requires an Invitee."""
    xml = build_request_xml("Trip", Trip(display_name="T", trip_invitees=Invitees()))
    assert "TripInvitees" not in xml


def test_object_without_its_required_segment_fails_request_validation() -> None:
    assert AirObject(display_name="no segments").segments == []  # the model allows it
    with pytest.raises(TripItValidationError, match="Missing child element"):
        build_request_xml("AirObject", AirObject(display_name="no segments"))


@pytest.mark.parametrize(
    ("tag", "build", "facet"),
    [
        (
            "AirObject",
            lambda: AirObject(segments=[AirSegment(start_airport_code="seattle")]),
            "pattern",
        ),
        ("Trip", lambda: Trip(trip_purposes=TripPurposes(purpose_type_code="Z")), "enumeration"),
        ("Trip", lambda: Trip(id="not-a-number"), "xs:positiveInteger"),
    ],
    ids=["pattern", "enumeration", "integer id"],
)
def test_xsd_facets_are_enforced_when_the_request_is_built(
    tag: str, build: Callable[[], TripItModel], facet: str
) -> None:
    """Models keep restricted types as plain `str`; the request XSD is the gate."""
    model = build()  # the model itself accepts the value
    with pytest.raises(TripItValidationError, match=facet):
        build_request_xml(tag, model)


# ---------------------------------------------------------------- RequiredStr


class _Tagged(TripItModel, tag="Tagged"):
    """`RequiredStr` on a field whose wire tag differs from its name."""

    label: RequiredStr = element(tag="Label")
    note: str | None = element(default=None)


@pytest.mark.parametrize("xml", [b"<Tagged><Label/></Tagged>", b"<Tagged><Label></Label></Tagged>"])
def test_required_str_honours_an_explicit_tag(xml: bytes) -> None:
    parsed = _Tagged.from_xml(xml)

    assert parsed.label == ""
    assert _Tagged.from_xml(parsed.to_xml(skip_empty=True)) == parsed


def test_required_str_with_an_explicit_tag_is_still_required() -> None:
    with pytest.raises(ValidationError, match="label"):
        _Tagged.from_xml(b"<Tagged><note>n</note></Tagged>")
