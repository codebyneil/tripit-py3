"""Behavioural conformance: schema-valid XML in, the same schema-valid XML out.

The documents here are generated from the XSDs alone (`tests/xsd_support`), so
they are independent of the models: if a model drops, renames, retypes or
reorders anything the schema declares, a leaf goes missing or the re-serialized
document stops validating.

Three variants of each instance are exercised:

- `full` — every element of every type, repeatable ones twice.
- `minimal` — only what the XSD requires.
- `empty_strings` — `full`, with every required unconstrained `xs:string` empty
  (schema-valid, and historically misread as a missing field).
"""

from collections.abc import Callable

import pytest
from lxml import etree

from tests import xsd_support as xsd
from tripit.exceptions import TripItValidationError
from tripit.models import (
    AirObject,
    AirSegment,
    AppleFoundationModel,
    Emissions,
    Profile,
    Response,
    Trip,
    UserSettings,
)
from tripit.models._base import TripItModel
from tripit.xml import build_request_xml, validate_response_xml

SCHEMA = xsd.load_schema()

# Named XSD types that have a concrete model. (`Object` / `ReservationObject`
# are abstract bases: no element is ever declared with those types.)
CONCRETE_TYPES = sorted(
    name
    for name in SCHEMA.named_complex_types()
    if xsd.model_for(name) is not None and name not in xsd.RENAMED
)

# `<Request>` choice members that have a model.
REQUEST_MEMBERS = sorted(
    member.name
    for member in SCHEMA.complex_types["Request"].own
    if xsd.model_for(member.type) is not None
)

# Known gap. `skip_empty` drops a child element that is present but empty, even
# a required one. AirSegment & co. and DateTime have no required content, so
# `<Segment/>` and `<DepartureDateTime/>` are schema-valid — and the `minimal`
# instance of these types is exactly that. Serializing drops the child, leaving
# the parent without the element the XSD requires.
DROPS_EMPTY_REQUIRED_CHILD = {
    "AirObject",
    "CruiseObject",
    "RailObject",
    "SeatTrackerSearch",
    "TransportObject",
}


def _cases(names: list[str], *, raises: type[Exception]) -> list:
    """(variant, name) for every combination, with the known gap marked xfail."""
    known_gap = pytest.mark.xfail(
        strict=True,
        raises=raises,
        reason="skip_empty drops a required child element that is present but empty",
    )
    return [
        pytest.param(
            variant,
            name,
            id=f"{name}-{variant}",
            marks=[known_gap]
            if variant == xsd.MINIMAL and name in DROPS_EMPTY_REQUIRED_CHILD
            else [],
        )
        for name in names
        for variant in xsd.VARIANTS
    ]


def _models_in(value: object) -> set[str]:
    """Names of every model class instantiated anywhere under `value`."""
    if isinstance(value, list):
        return set().union(*(_models_in(item) for item in value))
    if not isinstance(value, TripItModel):
        return set()
    found = {type(value).__name__}
    for name in type(value).model_fields:
        found |= _models_in(getattr(value, name))
    return found


# ---------------------------------------------------------------- whole Response


@pytest.mark.parametrize("variant", xsd.VARIANTS)
def test_generated_response_is_schema_valid(variant: str) -> None:
    """Guards the generator: everything below assumes its output is valid."""
    validate_response_xml(xsd.build_response(variant))


@pytest.mark.parametrize("variant", xsd.VARIANTS)
def test_response_roundtrips_unchanged_and_stays_schema_valid(variant: str) -> None:
    raw = xsd.build_response(variant)

    out = Response.from_xml(raw).to_xml(skip_empty=True)

    validate_response_xml(out)  # element order, required children, value formats
    assert xsd.leaves(etree.fromstring(out)) == xsd.leaves(etree.fromstring(raw))


def test_full_response_reaches_every_response_model() -> None:
    """The `full` document really does exercise every type a Response can hold."""
    parsed = Response.from_xml(xsd.build_response(xsd.FULL))

    reachable = {
        cls
        for xsd_type in SCHEMA.reachable_from("Response")
        for cls in xsd.audit().compared[xsd_type]
    }
    assert _models_in(parsed) == reachable - set(xsd.RENAMED.values())


def test_element_order_is_irrelevant_on_reads() -> None:
    """TripIt doesn't honour the XSD's sequence order, so neither do reads."""
    tree = xsd.build_instance("Response", "Response", xsd.FULL)

    in_order = Response.from_xml(etree.tostring(tree))
    reversed_order = Response.from_xml(etree.tostring(xsd.reversed_copy(tree)))

    assert reversed_order == in_order


# ---------------------------------------------------------------- every type


@pytest.mark.parametrize(("variant", "xsd_type"), _cases(CONCRETE_TYPES, raises=AssertionError))
def test_type_roundtrips_unchanged(variant: str, xsd_type: str) -> None:
    """Covers the types no Response reaches too (seat maps, CrsTripDetails)."""
    cls = xsd.model_for(xsd_type)
    instance = xsd.build_instance(cls.__xml_tag__, xsd_type, variant)

    out = cls.from_xml(etree.tostring(instance)).to_xml(skip_empty=True)

    assert xsd.leaves(etree.fromstring(out)) == xsd.leaves(instance)


# ---------------------------------------------------------------- requests


@pytest.mark.parametrize(("variant", "tag"), _cases(REQUEST_MEMBERS, raises=TripItValidationError))
def test_request_payload_is_schema_valid_and_complete(variant: str, tag: str) -> None:
    """Model -> `<Request>` validates against the request XSD and loses nothing."""
    member = next(m for m in SCHEMA.complex_types["Request"].own if m.name == tag)
    cls = xsd.model_for(member.type)
    instance = xsd.build_instance(cls.__xml_tag__, member.type, variant)
    model = cls.from_xml(etree.tostring(instance))

    request = etree.fromstring(build_request_xml(tag, model).encode())  # validates

    [payload] = request
    payload.tag = instance.tag
    assert xsd.leaves(payload) == xsd.leaves(instance)


# ---------------------------------------------------------------- extensions

EXTENSIONS_RESPONSE = b"""\
<Response>
  <timestamp>1</timestamp>
  <num_bytes>1</num_bytes>
  <Trip>
    <id>111</id>
    <display_name>Trip</display_name>
    <is_trip_owner_inner_circle_sharer>true</is_trip_owner_inner_circle_sharer>
  </Trip>
  <AirObject>
    <id>222</id>
    <Segment>
      <Emissions><co2>123.4</co2></Emissions>
      <start_airport_code>SEA</start_airport_code>
    </Segment>
  </AirObject>
  <Profile ref="P1">
    <UserSettings>
      <AppleFoundationModel><is_opted_in>true</is_opted_in></AppleFoundationModel>
    </UserSettings>
    <is_client>true</is_client>
    <is_pro>false</is_pro>
    <screen_name>s</screen_name>
    <public_display_name>S</public_display_name>
    <profile_url>/u</profile_url>
  </Profile>
  <total_items>1</total_items>
</Response>
"""


def test_extensions_are_parsed_and_kept_by_to_xml() -> None:
    parsed = Response.from_xml(EXTENSIONS_RESPONSE)

    assert parsed.trips[0].is_trip_owner_inner_circle_sharer is True
    assert parsed.air_objects[0].segments[0].emissions == Emissions(co2="123.4")
    assert parsed.profiles[0].user_settings.apple_foundation_model.is_opted_in is True
    assert parsed.total_items == 1

    out = parsed.to_xml(skip_empty=True)
    assert xsd.leaves(etree.fromstring(out)) == xsd.leaves(etree.fromstring(EXTENSIONS_RESPONSE))


@pytest.mark.parametrize(
    ("tag", "build", "extension_tag"),
    [
        (
            "Trip",
            lambda: Trip(display_name="T", is_trip_owner_inner_circle_sharer=True),
            "is_trip_owner_inner_circle_sharer",
        ),
        (
            "AirObject",
            lambda: AirObject(
                segments=[AirSegment(start_airport_code="SEA", emissions=Emissions(co2="1.2"))]
            ),
            "Emissions",
        ),
        (
            "Profile",
            lambda: Profile(
                ref="P1",
                is_client=True,
                is_pro=False,
                screen_name="s",
                public_display_name="S",
                profile_url="/u",
                user_settings=UserSettings(
                    apple_foundation_model=AppleFoundationModel(is_opted_in=True)
                ),
            ),
            "AppleFoundationModel",
        ),
    ],
    ids=["Trip", "AirObject", "Profile"],
)
def test_extensions_are_left_out_of_requests(
    tag: str, build: Callable[[], TripItModel], extension_tag: str
) -> None:
    """The request XSD rejects them, so they must not be echoed back."""
    model = build()
    before = model.model_copy(deep=True)

    request = etree.fromstring(build_request_xml(tag, model).encode())  # validates

    assert request.find(f".//{extension_tag}") is None
    assert model == before, "building a request must not mutate the caller's model"
