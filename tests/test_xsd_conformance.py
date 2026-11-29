"""Field-level conformance: every XSD complexType vs. its pydantic model.

`tests/xsd_support.audit()` walks the three shipped XSDs and compares each
complexType with its model class element by element: names, attributes,
min/maxOccurs, Python type, and (for `xs:sequence` types) order.

Most categories must be empty. Where the models deviate from the XSD on purpose
the deviation is pinned below as an exact set, so that a *new* deviation — or an
XSD update the models haven't caught up with — fails here instead of slipping
through. Fixing a pinned deviation fails too: delete the pin along with it.
"""

import datetime as dt
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import pytest
from pydantic_xml import attr, element

import tripit.models
from tests import xsd_support as xsd
from tripit import TripIt
from tripit.models import enums
from tripit.models._base import EXTENSION, RequiredStr, TripItModel

# ---------------------------------------------------------------- pinned deviations

# Elements TripIt emits that the published XSD does not declare. Modelled so
# strict parsing accepts them, tagged EXTENSION so requests leave them out.
# Keep in sync with docs/README.md.
EXTENSIONS = {
    "AirSegment.Emissions",
    "Response.total_items",
    "Trip.is_trip_owner_inner_circle_sharer",
    "UserSettings.AppleFoundationModel",
}

# XSD `minOccurs="1"` that the models don't enforce: a wrapper/segment list may
# be empty, and ImageData's two children are optional. Reads are lenient here;
# on writes the request XSD validation still rejects a missing required child.
NOT_ENFORCED_AS_REQUIRED = {
    "AdditionalFactors.AdditionalFactor",
    "AirObject.Segment",
    "BillingPeriods.BillingPeriod",
    "CruiseObject.Segment",
    "GroupInvitees.Group",
    "GroupMemberships.Group",
    "ITAircraftSeatMap.ITAircraftSeatMapSections.ITAircraftSeatMapSection",
    "ITAircraftSeatMapRow.ITAircraftSeatMapSeats.ITAircraftSeatMapSeat",
    "ITAircraftSeatMapSection.ITAircraftSeatMapRows.ITAircraftSeatMapRow",
    "ImageData.content",
    "ImageData.mime_type",
    "Invitees.Invitee",
    "NotificationSettings.NotificationSetting",
    "ProfileEmailAddresses.ProfileEmailAddress",
    "RailObject.Segment",
    "TransportObject.Segment",
    "TripCrsRemarks.TripCrsRemark",
    "TripStatuses.TripStatus",
}

# Python type differs from the XSD type's natural binding.
TYPE_DEVIATIONS = {
    # Integer-typed IDs are modelled as opaque `str` (see models/_base.py).
    "Agency.partner_agency_id",
    "AirSegment.id",
    "CruiseSegment.id",
    "Image.id",
    "Image.segment_id",
    "Object.id",
    "Object.trip_id",
    "PartnerAgency.partner_agency_id",
    "PointsProgram.id",
    "RailSegment.id",
    "SeatTrackerSearch.id",
    "SeatTrackerSubscription.id",
    "SeatTrackerSubscription.trip_item_id",
    "TransportSegment.id",
    "Trip.id",
    # FlightStatusCode restricts xs:integer; kept as `str` like the other codes.
    "FlightStatus.flight_status",
    # xs:base64Binary kept as its base64 text rather than decoded to bytes.
    "ImageData.content",
}

# These two types are an `xs:choice maxOccurs="unbounded"`, which technically
# lets any child repeat. The models bind the non-list children as scalars, so a
# repeated one is rejected.
REPEATABLE_BY_CHOICE_BUT_SCALAR = {
    "SeatTrackerCriteria.adjacent_seat_amount",
    "SeatTrackerCriteria.individual_seat",
    "SeatTrackerCriteria.qualifier",
    "SeatTrackerCriteria.should_find_bulkhead_row",
    "SeatTrackerCriteria.should_find_economy_seats",
    "SeatTrackerCriteria.should_find_exit_row",
    "SeatTrackerCriteria.should_find_first_class",
    "SeatTrackerCriteria.should_find_premium_seats",
    "SeatTrackerSubscriptionMatches.LastUpdatedDateTime",
    "SeatTrackerSubscriptionMatches.last_updated_timestamp",
    "SeatTrackerSubscriptionMatches.num_matches",
}

# `Request` is assembled by `tripit.xml.build_request_xml`, not by a model.
NOT_MODELLED = xsd.EXCLUDED_TYPES | {"Request"}

# `<Request>` choice members the client has no create_/replace_ method for.
REQUEST_MEMBERS_WITHOUT_CLIENT_METHOD = {
    "EmailMessage",
    "Invitation",
    "Profile",
    "SeatTrackerSubscription",
    "TripInvitations",
    "TripItemShare",
}

# Anonymous XSD enumerations -> the enum that mirrors them.
ANONYMOUS_ENUMS = {
    "ImageData.mime_type": "ImageMimeType",
    "SeatTrackerCriteria.seat_preferences.seat_preference": "SeatPreference",
    "SeatTrackerCriteria.area_preferences.area_preference": "AreaPreference",
}


@pytest.fixture(scope="module")
def schema() -> xsd.Schema:
    return xsd.load_schema()


@pytest.fixture(scope="module")
def audit() -> xsd.Audit:
    return xsd.audit()


# ---------------------------------------------------------------- the schemas


@pytest.mark.parametrize("path", [xsd.OBJ_XSD, xsd.REQ_XSD, xsd.RES_XSD], ids=lambda p: p.name)
def test_shipped_schema_matches_the_documented_copy(path: Path) -> None:
    """`docs/` holds the reference copy; the package ships (and tests read) its own."""
    documented = Path(__file__).parent.parent / "docs" / path.name
    assert path.read_bytes() == documented.read_bytes()


# ---------------------------------------------------------------- coverage


def test_every_complex_type_is_compared_or_deliberately_unmodelled(
    schema: xsd.Schema, audit: xsd.Audit
) -> None:
    never_compared = set(schema.complex_types) - set(audit.compared)
    assert never_compared == NOT_MODELLED


def test_every_model_class_is_backed_by_an_xsd_type_or_an_extension(audit: xsd.Audit) -> None:
    extension_classes = {
        binding.python_type.__name__
        for cls in xsd.model_classes().values()
        for binding in xsd.bindings(cls).values()
        if binding.is_extension and isinstance(binding.python_type, type)
        if issubclass(binding.python_type, TripItModel)
    }
    unbacked = set(xsd.model_classes()) - audit.compared_classes
    assert unbacked == extension_classes == {"Emissions", "AppleFoundationModel"}


def test_every_public_model_class_is_exported() -> None:
    public = {name for name in xsd.model_classes() if not name.startswith("_")}
    assert public - set(tripit.models.__all__) == set()


# ---------------------------------------------------------------- field level


@pytest.mark.parametrize(
    "category",
    [
        xsd.MISSING_ELEMENT,
        xsd.MISSING_ATTRIBUTE,
        xsd.EXTRA_ATTRIBUTE,
        xsd.ATTRIBUTE_USE,
        xsd.CARDINALITY,
        xsd.STRICTER_THAN_XSD,
        xsd.ORDER,
    ],
)
def test_models_match_the_xsd(audit: xsd.Audit, category: str) -> None:
    assert audit[category] == set()


def test_out_of_schema_fields_are_exactly_the_tagged_extensions(audit: xsd.Audit) -> None:
    assert audit[xsd.UNTAGGED_EXTRA] == set(), "field not in the XSD and not tagged EXTENSION"
    assert audit[xsd.MISTAGGED_EXTENSION] == set(), "field tagged EXTENSION but in the XSD"
    assert audit[xsd.TAGGED_EXTRA] == EXTENSIONS


def test_extension_fields_are_optional() -> None:
    """Requests reset them to their default, so they must have one."""
    required = [
        f"{cls.__name__}.{binding.field_name}"
        for cls in xsd.model_classes().values()
        for binding in xsd.bindings(cls).values()
        if binding.is_extension and binding.is_required
    ]
    assert required == []


def test_required_elements_not_enforced_by_the_models_are_pinned(audit: xsd.Audit) -> None:
    assert audit[xsd.LAXER_THAN_XSD] == NOT_ENFORCED_AS_REQUIRED


def test_type_deviations_are_pinned(audit: xsd.Audit) -> None:
    assert audit[xsd.TYPE] == TYPE_DEVIATIONS


def test_scalars_inside_unbounded_choices_are_pinned(audit: xsd.Audit) -> None:
    assert audit[xsd.CHOICE_REPEAT_AS_SCALAR] == REPEATABLE_BY_CHOICE_BUT_SCALAR


def test_required_plain_strings_keep_empty_values(audit: xsd.Audit) -> None:
    """Every required, unconstrained xs:string is `RequiredStr` — and nothing else is.

    Without it pydantic-xml reads the schema-valid `<screen_name/>` as a missing
    field.
    """
    assert audit[xsd.EMPTY_STRING] == set()


# ---------------------------------------------------------------- enumerations


def test_enums_mirror_the_xsd_enumerations(schema: xsd.Schema) -> None:
    python_enums = {
        name: {member.value for member in value}
        for name, value in vars(enums).items()
        if isinstance(value, type) and issubclass(value, StrEnum) and value is not StrEnum
    }
    xsd_enums = {
        ANONYMOUS_ENUMS.get(name, name): set(simple.enumeration)
        for name, simple in schema.simple_types.items()
        if simple.enumeration
    }
    assert python_enums == xsd_enums


# ---------------------------------------------------------------- client coverage


def test_request_choice_members_have_client_methods_or_are_pinned(schema: xsd.Schema) -> None:
    without_method = set()
    for member in schema.complex_types["Request"].own:
        entity = member.name.removesuffix("Object").lower()
        if not (hasattr(TripIt, f"create_{entity}") and hasattr(TripIt, f"replace_{entity}")):
            without_method.add(member.name)
    assert without_method == REQUEST_MEMBERS_WITHOUT_CLIENT_METHOD


# ---------------------------------------------------------------- the auditor itself
#
# An auditor that silently finds nothing would make every test above pass, so
# check it against models that are wrong on purpose. Each class mis-models one
# real XSD type.


class _BrokenBillingPeriod(TripItModel, tag="BillingPeriod"):
    # XSD: sequence(product_type_code, end_date, hard_end_date), all required.
    hard_end_date: dt.date | None = element(default=None)  # optional, and out of order
    end_date: list[dt.date] = element(default_factory=list)  # list for maxOccurs=1
    product_type_code: str = element()  # plain str where RequiredStr is needed
    surprise: str | None = element(default=None)  # not in the XSD, untagged


class _BrokenInvitee(TripItModel, tag="Invitee"):
    # XSD: required @profile_ref; is_read_only + is_traveler required booleans;
    # is_owner, profile_ref_v2, inviter_profile_ref optional.
    profile_ref: str | None = attr(default=None)  # optional where use="required"
    extra_attribute: str | None = attr(default=None)
    is_read_only: Decimal = element()  # wrong type
    is_traveler: bool = element()
    is_owner: bool = element()  # required where minOccurs=0
    profile_ref_v2: Annotated[str | None, EXTENSION] = element(default=None)  # is in the XSD
    # inviter_profile_ref missing


class _BrokenGroup(TripItModel, tag="Group"):
    # XSD: display_name, url, unique_name (strings), is_free (boolean) — all required.
    display_name: RequiredStr = element()
    url: RequiredStr = element()
    unique_name: RequiredStr = element()
    is_free: bool = element()
    made_up: Annotated[RequiredStr | None, EXTENSION] = element(default=None)


def _audit_of(xsd_type: str, cls: type[TripItModel]) -> dict[str, set[str]]:
    result = xsd.Audit()
    xsd.compare(xsd.load_schema(), xsd_type, cls, result)
    return {category: found for category, found in result.findings.items() if found}


def test_auditor_reports_every_kind_of_mismatch() -> None:
    assert _audit_of("BillingPeriod", _BrokenBillingPeriod) == {
        xsd.LAXER_THAN_XSD: {"BillingPeriod.hard_end_date", "BillingPeriod.end_date"},
        xsd.CARDINALITY: {"BillingPeriod.end_date"},
        xsd.EMPTY_STRING: {"BillingPeriod.product_type_code"},
        xsd.UNTAGGED_EXTRA: {"BillingPeriod.surprise"},
        xsd.ORDER: {"BillingPeriod"},
    }
    assert _audit_of("Invitee", _BrokenInvitee) == {
        xsd.ATTRIBUTE_USE: {"Invitee.@profile_ref"},
        xsd.EXTRA_ATTRIBUTE: {"Invitee.@extra_attribute"},
        xsd.TYPE: {"Invitee.is_read_only"},
        xsd.STRICTER_THAN_XSD: {"Invitee.is_owner"},
        xsd.MISTAGGED_EXTENSION: {"Invitee.profile_ref_v2"},
        xsd.MISSING_ELEMENT: {"Invitee.inviter_profile_ref"},
    }
    assert _audit_of("Group", _BrokenGroup) == {xsd.TAGGED_EXTRA: {"Group.made_up"}}


def test_auditor_reports_a_missing_attribute() -> None:
    class NoRef(TripItModel, tag="Invitee"):
        is_read_only: bool = element()
        is_traveler: bool = element()
        is_owner: bool | None = element(default=None)
        profile_ref_v2: str | None = element(default=None)
        inviter_profile_ref: str | None = element(default=None)

    assert _audit_of("Invitee", NoRef) == {xsd.MISSING_ATTRIBUTE: {"Invitee.@profile_ref"}}
