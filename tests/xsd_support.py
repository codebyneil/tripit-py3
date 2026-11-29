"""XSD introspection, model introspection and instance generation for the tests.

Everything here is derived from the three schemas shipped in
`src/tripit/schemas/`, so the conformance tests follow the XSDs when they
change instead of restating them.

Three pieces:

- `load_schema()` — the complexTypes / simpleTypes of all three XSDs, with each
  type's content model flattened to an ordered element list.
- `audit()` — a field-by-field comparison of XSD types against model classes.
- `build_instance()` — a schema-valid XML instance of any type, generated from
  the XSD alone (never from the models, so it is independent evidence).
"""

import datetime as dt
import functools
import types
import typing
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from lxml import etree
from pydantic_xml import XmlFieldValidator
from pydantic_xml.model import XmlEntityInfo
from pydantic_xml.typedefs import EntityLocation

from tripit.models import (
    common,
    envelope,
    objects,
    points,
    profile,
    seattracker,
    trip,
)
from tripit.models._base import TripItModel, is_extension

XS = "{http://www.w3.org/2001/XMLSchema}"
SCHEMA_DIR = Path(__file__).parent.parent / "src" / "tripit" / "schemas"
OBJ_XSD = SCHEMA_DIR / "tripit-api-obj-v1.xsd"
REQ_XSD = SCHEMA_DIR / "tripit-api-req-v1.xsd"
RES_XSD = SCHEMA_DIR / "tripit-api-res-v1.xsd"

# XSD complexTypes we deliberately don't model: collaboration / request-action
# shapes (see docs/README.md "Coverage & intentional exclusions").
EXCLUDED_TYPES = frozenset(
    {
        "Addresses",
        "ConnectionRequest",
        "EmailAddresses",
        "EmailMessage",
        "Invitation",
        "TripInvitations",
        "TripItemShare",
        "TripShare",
        "TravelGroupTripShare",
    }
)

# XSD type name -> our class name where they differ.
RENAMED = {"Object": "BaseObject", "ReservationObject": "BaseReservationObject"}

UNBOUNDED = float("inf")


# ---------------------------------------------------------------- XSD side


@dataclass(frozen=True)
class Element:
    name: str
    type: str  # a named type, or "Parent.element" for an anonymous one
    min_occurs: int  # effective: 0 inside a choice or an optional group
    max_occurs: float  # the element's own maxOccurs
    in_repeating_choice: bool  # sits in an xs:choice with maxOccurs > 1

    @property
    def is_list(self) -> bool:
        return self.max_occurs > 1

    @property
    def is_required(self) -> bool:
        return self.min_occurs >= 1


@dataclass(frozen=True)
class Attribute:
    name: str
    type: str
    required: bool


@dataclass
class ComplexType:
    name: str
    source: str  # XSD file name
    base: str | None = None
    compositor: str = ""  # outermost particle of the type's *own* content
    own: list[Element] = field(default_factory=list)
    attributes: list[Attribute] = field(default_factory=list)
    has_exclusive_choice: bool = False  # an xs:choice that picks ONE branch

    @property
    def is_anonymous(self) -> bool:
        return "." in self.name


@dataclass(frozen=True)
class SimpleType:
    base: str
    enumeration: tuple[str, ...]
    patterns: tuple[str, ...]

    @property
    def is_constrained(self) -> bool:
        return bool(self.enumeration or self.patterns)


@dataclass
class Schema:
    complex_types: dict[str, ComplexType] = field(default_factory=dict)
    simple_types: dict[str, SimpleType] = field(default_factory=dict)
    global_elements: dict[str, str] = field(default_factory=dict)

    def elements(self, type_name: str) -> list[tuple[str, Element]]:
        """Inherited + own elements in document order, as (declaring type, element)."""
        ct = self.complex_types[type_name]
        inherited = self.elements(ct.base) if ct.base else []
        return inherited + [(type_name, el) for el in ct.own]

    def attributes(self, type_name: str) -> list[Attribute]:
        ct = self.complex_types[type_name]
        return (self.attributes(ct.base) if ct.base else []) + ct.attributes

    def is_sequence(self, type_name: str) -> bool:
        """True if element order is significant all the way up the base chain."""
        ct = self.complex_types[type_name]
        if ct.compositor != "sequence":
            return False
        return self.is_sequence(ct.base) if ct.base else True

    def builtin(self, type_name: str) -> str:
        """Resolve a simple type name to its `xs:` builtin."""
        simple = self.simple_types.get(type_name)
        return simple.base if simple else type_name

    def named_complex_types(self) -> list[str]:
        return [name for name, ct in self.complex_types.items() if not ct.is_anonymous]

    def reachable_from(self, type_name: str) -> set[str]:
        seen: set[str] = set()
        stack = [type_name]
        while stack:
            current = stack.pop()
            if current in seen or current not in self.complex_types:
                continue
            seen.add(current)
            ct = self.complex_types[current]
            if ct.base:
                stack.append(ct.base)
            stack.extend(el.type for el in ct.own)
        return seen


def _occurs(node: etree._Element) -> tuple[int, float]:
    max_raw = node.get("maxOccurs", "1")
    return int(node.get("minOccurs", "1")), UNBOUNDED if max_raw == "unbounded" else int(max_raw)


def _simple_type(node: etree._Element) -> SimpleType:
    restriction = node.find(f"{XS}restriction")
    return SimpleType(
        base=restriction.get("base"),
        enumeration=tuple(e.get("value") for e in restriction.findall(f"{XS}enumeration")),
        patterns=tuple(p.get("value") for p in restriction.findall(f"{XS}pattern")),
    )


def _walk(
    schema: Schema,
    ct: ComplexType,
    node: etree._Element,
    *,
    optional: bool,
    repeating_choice: bool,
    top: bool,
) -> None:
    for child in node:
        if not isinstance(child.tag, str):
            continue  # comment
        tag = child.tag.removeprefix(XS)
        if tag in ("sequence", "all", "choice"):
            min_occurs, max_occurs = _occurs(child)
            if top and not ct.compositor:
                ct.compositor = tag
            is_choice = tag == "choice"
            if is_choice and max_occurs == 1:
                ct.has_exclusive_choice = True
            _walk(
                schema,
                ct,
                child,
                optional=optional or min_occurs == 0 or is_choice,
                repeating_choice=repeating_choice or (is_choice and max_occurs > 1),
                top=False,
            )
        elif tag == "element":
            min_occurs, max_occurs = _occurs(child)
            name = child.get("name")
            type_name = child.get("type")
            if type_name is None:
                type_name = f"{ct.name}.{name}"
                anonymous_complex = child.find(f"{XS}complexType")
                if anonymous_complex is not None:
                    sub = ComplexType(type_name, ct.source)
                    schema.complex_types[type_name] = sub
                    _walk(
                        schema,
                        sub,
                        anonymous_complex,
                        optional=False,
                        repeating_choice=False,
                        top=True,
                    )
                else:
                    schema.simple_types[type_name] = _simple_type(child.find(f"{XS}simpleType"))
            ct.own.append(
                Element(
                    name, type_name, 0 if optional else min_occurs, max_occurs, repeating_choice
                )
            )
        elif tag == "attribute":
            ct.attributes.append(
                Attribute(child.get("name"), child.get("type"), child.get("use") == "required")
            )
        elif tag == "complexContent":
            extension = child.find(f"{XS}extension")
            ct.base = extension.get("base")
            _walk(
                schema,
                ct,
                extension,
                optional=optional,
                repeating_choice=repeating_choice,
                top=True,
            )


@functools.cache
def load_schema() -> Schema:
    schema = Schema()
    for path in (OBJ_XSD, REQ_XSD, RES_XSD):
        for node in etree.parse(str(path)).getroot():
            if not isinstance(node.tag, str):
                continue
            tag = node.tag.removeprefix(XS)
            if tag == "complexType":
                ct = ComplexType(node.get("name"), path.name)
                schema.complex_types[ct.name] = ct
                _walk(schema, ct, node, optional=False, repeating_choice=False, top=True)
            elif tag == "simpleType":
                schema.simple_types[node.get("name")] = _simple_type(node)
            elif tag == "element":
                schema.global_elements[node.get("name")] = node.get("type")
    return schema


# ---------------------------------------------------------------- model side

MODEL_MODULES = (common, envelope, objects, points, profile, seattracker, trip)

# The Python type each XSD builtin is expected to bind to.
PYTHON_TYPE = {
    "xs:string": str,
    "xs:boolean": bool,
    "xs:integer": int,
    "xs:positiveInteger": int,
    "xs:nonNegativeInteger": int,
    "xs:decimal": Decimal,
    "xs:double": float,
    "xs:date": dt.date,
    "xs:time": dt.time,
    "xs:dateTime": dt.datetime,
    "xs:base64Binary": bytes,
}


@functools.cache
def model_classes() -> dict[str, type[TripItModel]]:
    """Every model class defined in `tripit.models`, by class name."""
    found: dict[str, type[TripItModel]] = {}
    for module in MODEL_MODULES:
        for name, value in vars(module).items():
            if (
                isinstance(value, type)
                and issubclass(value, TripItModel)
                and value is not TripItModel
                and value.__module__ == module.__name__
            ):
                found[name] = value
    return found


def model_for(xsd_type: str) -> type[TripItModel] | None:
    """The model class named after an XSD complexType, if any."""
    return model_classes().get(RENAMED.get(xsd_type, xsd_type))


@dataclass(frozen=True)
class Binding:
    """How one model field binds to the wire."""

    field_name: str
    is_attribute: bool
    python_type: object  # annotation with Optional[...] / list[...] peeled off
    is_list: bool
    is_required: bool
    is_extension: bool
    keeps_empty_string: bool  # typed `RequiredStr`


def _peel(annotation: object) -> tuple[object, bool]:
    """Strip `X | None` and `list[X]` -> (X, is_list)."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            annotation = args[0]
    if typing.get_origin(annotation) is list:
        return typing.get_args(annotation)[0], True
    return annotation, False


def bindings(cls: type[TripItModel]) -> dict[str, Binding]:
    """Wire name (element tag / attribute name) -> binding, in field order."""
    out: dict[str, Binding] = {}
    for name, info in cls.model_fields.items():
        entity = next((m for m in info.metadata if isinstance(m, XmlEntityInfo)), None)
        python_type, is_list = _peel(info.annotation)
        out[(entity.path if entity and entity.path else None) or name] = Binding(
            field_name=name,
            is_attribute=entity is not None and entity.location is EntityLocation.ATTRIBUTE,
            python_type=python_type,
            is_list=is_list,
            is_required=info.is_required(),
            is_extension=is_extension(info),
            keeps_empty_string=any(isinstance(m, XmlFieldValidator) for m in info.metadata),
        )
    return out


# ---------------------------------------------------------------- the audit


@dataclass
class Audit:
    """Findings of an XSD <-> model comparison.

    Each finding is a `"DeclaringXsdType.wire_name"` label, so an inherited
    element is reported once (against the type that declares it), not once per
    subclass.
    """

    compared: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    findings: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))

    def __getitem__(self, category: str) -> set[str]:
        return self.findings[category]

    @property
    def compared_classes(self) -> set[str]:
        return {name for names in self.compared.values() for name in names}


# Finding categories.
MISSING_ELEMENT = "missing_element"  # in the XSD, not on the model
MISSING_ATTRIBUTE = "missing_attribute"
EXTRA_ATTRIBUTE = "extra_attribute"
ATTRIBUTE_USE = "attribute_use"  # required-ness of an attribute differs
UNTAGGED_EXTRA = "untagged_extra"  # on the model, not in the XSD, not EXTENSION
TAGGED_EXTRA = "tagged_extra"  # on the model, not in the XSD, tagged EXTENSION
MISTAGGED_EXTENSION = "mistagged_extension"  # tagged EXTENSION but in the XSD
CARDINALITY = "cardinality"  # list vs scalar disagrees with maxOccurs
CHOICE_REPEAT_AS_SCALAR = "choice_repeat_as_scalar"  # may repeat via xs:choice
STRICTER_THAN_XSD = "stricter_than_xsd"  # optional in XSD, required on model
LAXER_THAN_XSD = "laxer_than_xsd"  # required in XSD, optional on model
TYPE = "type"  # Python type differs from the XSD type's natural binding
ORDER = "order"  # sequence type whose field order differs
EMPTY_STRING = "empty_string"  # RequiredStr used where it shouldn't be, or not used where it should


def compare(schema: Schema, xsd_type: str, cls: type[TripItModel], result: Audit) -> None:
    """Compare one XSD complexType with one model class, recursing into children."""
    if cls.__name__ in result.compared[xsd_type]:
        return
    result.compared[xsd_type].add(cls.__name__)

    fields = bindings(cls)
    element_fields = {k: v for k, v in fields.items() if not v.is_attribute}
    attribute_fields = {k: v for k, v in fields.items() if v.is_attribute}

    xsd_attributes = {a.name: a for a in schema.attributes(xsd_type)}
    for name, attribute in xsd_attributes.items():
        if name not in attribute_fields:
            result[MISSING_ATTRIBUTE].add(f"{xsd_type}.@{name}")
        elif attribute.required != attribute_fields[name].is_required:
            result[ATTRIBUTE_USE].add(f"{xsd_type}.@{name}")
    for name in attribute_fields.keys() - xsd_attributes.keys():
        result[EXTRA_ATTRIBUTE].add(f"{xsd_type}.@{name}")

    declared = schema.elements(xsd_type)
    xsd_names = [el.name for _, el in declared]
    for declaring_type, el in declared:
        label = f"{declaring_type}.{el.name}"
        binding = element_fields.get(el.name)
        if binding is None:
            result[MISSING_ELEMENT].add(label)
            continue
        if binding.is_extension:
            result[MISTAGGED_EXTENSION].add(label)

        if el.is_list != binding.is_list:
            result[CARDINALITY].add(label)
        elif el.in_repeating_choice and not binding.is_list:
            result[CHOICE_REPEAT_AS_SCALAR].add(label)
        if el.is_required and not binding.is_required:
            result[LAXER_THAN_XSD].add(label)
        if not el.is_required and binding.is_required:
            result[STRICTER_THAN_XSD].add(label)

        if el.type in schema.complex_types:
            if isinstance(binding.python_type, type) and issubclass(
                binding.python_type, TripItModel
            ):
                compare(schema, el.type, binding.python_type, result)
            else:
                result[TYPE].add(label)
            continue

        builtin = schema.builtin(el.type)
        if binding.python_type is not PYTHON_TYPE[builtin]:
            result[TYPE].add(label)
        simple = schema.simple_types.get(el.type)
        wants_empty_string = (
            el.is_required
            and not el.is_list
            and builtin == "xs:string"
            and not (simple and simple.is_constrained)
        )
        if wants_empty_string != binding.keeps_empty_string:
            result[EMPTY_STRING].add(label)

    for wire_name, binding in element_fields.items():
        if wire_name not in xsd_names:
            category = TAGGED_EXTRA if binding.is_extension else UNTAGGED_EXTRA
            result[category].add(f"{xsd_type}.{wire_name}")

    if schema.is_sequence(xsd_type):
        model_order = [name for name in element_fields if name in xsd_names]
        if model_order != [name for name in xsd_names if name in element_fields]:
            result[ORDER].add(xsd_type)


@functools.cache
def audit() -> Audit:
    """Compare every XSD complexType that has a model with that model."""
    schema = load_schema()
    result = Audit()
    for xsd_type in schema.named_complex_types():
        cls = model_for(xsd_type)
        if cls is not None:
            compare(schema, xsd_type, cls, result)
    return result


# ---------------------------------------------------------------- instances

# One valid sample per XSD builtin and per pattern-restricted type. A new
# pattern type in the XSD needs a sample here; the generated documents are
# validated against the schema, so a wrong sample is caught, not trusted.
SAMPLE = {
    "xs:string": "text",
    "xs:boolean": "true",
    "xs:integer": "7",
    "xs:positiveInteger": "7",
    "xs:nonNegativeInteger": "7",
    "xs:decimal": "47.443839",
    "xs:double": "1.5",
    "xs:date": "2025-07-24",
    "xs:time": "08:05:09",
    "xs:dateTime": "2025-07-24T08:05:09Z",
    "xs:base64Binary": "aGVsbG8=",
    "UUID": "0123abcd-0123-9abc-0123-0123456789ab",
    "NullableUUID": "0123abcd-0123-9abc-0123-0123456789ab",
    "AirportCode": "SEA",
    "AirlineCode": "AS",
    "AircraftSeatCode": "12A",
    "EmailAddress": "someone@example.com",
}

FULL = "full"  # every element; repeatable ones twice
MINIMAL = "minimal"  # required elements only
EMPTY_STRINGS = "empty_strings"  # FULL, but required unconstrained strings empty
VARIANTS = (FULL, MINIMAL, EMPTY_STRINGS)

PROFILE_REF = "P1"


class _Generator:
    def __init__(self, variant: str) -> None:
        self.schema = load_schema()
        self.variant = variant
        self.refs = 0

    def text(self, el: Element) -> str:
        simple = self.schema.simple_types.get(el.type)
        if simple and simple.enumeration:
            return simple.enumeration[0]
        if (
            self.variant == EMPTY_STRINGS
            and el.is_required
            and not el.is_list
            and self.schema.builtin(el.type) == "xs:string"
            and not (simple and simple.is_constrained)
        ):
            return ""
        return SAMPLE[el.type] if el.type in SAMPLE else SAMPLE[self.schema.builtin(el.type)]

    def fill(self, node: etree._Element, type_name: str) -> None:
        if self.schema.complex_types[type_name].has_exclusive_choice:
            raise NotImplementedError(f"{type_name}: exclusive xs:choice is not generated")
        for attribute in self.schema.attributes(type_name):
            if attribute.name == "ref":  # xs:key on Response/Profile: must be unique
                self.refs += 1
                node.set("ref", f"P{self.refs}")
            else:  # Invitee/@profile_ref is an xs:keyref to a Profile/@ref
                node.set(attribute.name, PROFILE_REF)
        for _, el in self.schema.elements(type_name):
            if self.variant == MINIMAL and not el.is_required:
                continue
            for _ in range(2 if el.is_list and self.variant != MINIMAL else 1):
                child = etree.SubElement(node, el.name)
                if el.type in self.schema.complex_types:
                    self.fill(child, el.type)
                else:
                    child.text = self.text(el)


def build_instance(tag: str, type_name: str, variant: str = FULL) -> etree._Element:
    """A schema-valid `<tag>` element of XSD type `type_name`."""
    node = etree.Element(tag)
    _Generator(variant).fill(node, type_name)
    return node


def build_response(variant: str = FULL) -> bytes:
    """A schema-valid `<Response>` document."""
    return etree.tostring(build_instance("Response", "Response", variant))


def leaves(node: etree._Element, path: str = "") -> list[tuple[str, str]]:
    """Every attribute and text leaf as (path, value), sorted."""
    here = f"{path}/{node.tag}"
    found = [(f"{here}/@{name}", value) for name, value in node.attrib.items()]
    children = [child for child in node if isinstance(child.tag, str)]
    if not children:
        found.append((here, node.text or ""))
    for child in children:
        found.extend(leaves(child, here))
    return sorted(found)


def reversed_copy(node: etree._Element) -> etree._Element:
    """A deep copy of `node` with the children of every element in reverse order."""
    copy = etree.Element(node.tag, dict(node.attrib))
    copy.text = node.text
    for child in reversed([c for c in node if isinstance(c.tag, str)]):
        copy.append(reversed_copy(child))
    return copy
