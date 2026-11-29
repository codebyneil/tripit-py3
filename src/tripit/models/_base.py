"""Shared base model and config for every TripIt XML model.

The TripIt v1 API speaks XML (the three XSDs under `docs/` are the authoritative
contract). We bind directly to that wire format with `pydantic-xml`:

- `search_mode="unordered"` — TripIt's object types are `xs:all` (order-agnostic)
  and even the sequenced `Response` is parsed without relying on element order.
- `extra="forbid"` — the library is intentionally strict: any element or
  attribute the models don't declare raises, so schema drift surfaces loudly
  rather than being silently dropped. The few fields TripIt emits that are *not*
  in the published XSD are modelled explicitly and tagged `EXTENSION` (see
  below and docs/README.md).
- Scalar coercion stays on (we do NOT use pydantic `strict=True`): XML leaves are
  text, and pydantic's lax mode turns `"true"`→bool, `"47.44"`→Decimal,
  `"2025-07-24"`→date, etc. Empty / self-closing *optional* elements (`<x/>`)
  coerce to `None`; a *required* `xs:string` keeps its empty value — see
  `RequiredStr`.

All entity IDs are opaque strings (XML carries no numeric type), so models use
plain `str` rather than any coercing alias.
"""

from typing import Annotated, Any

from pydantic import ConfigDict
from pydantic.fields import FieldInfo
from pydantic_xml import BaseXmlModel, XmlFieldSerializer, XmlFieldValidator
from pydantic_xml.element import XmlElementReader, XmlElementWriter
from pydantic_xml.model import SearchMode, XmlEntityInfo


class TripItModel(BaseXmlModel, search_mode=SearchMode.UNORDERED):
    """Base for every TripIt XML model. Strict, unordered, namespace-free."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        validate_assignment=False,
    )


# ---------- required xs:string ----------
#
# pydantic-xml reads an empty element as "no value", which is right for optional
# fields but wrong for a required `xs:string`: `<screen_name/>` is schema-valid
# and must not be reported as a missing field. These two hooks keep "present but
# empty" (-> "") distinct from "absent" (-> the usual "Field required" error),
# and write the element back even when it is empty, since a required element may
# not be dropped by `skip_empty`.


def _wire_tag(model: type[BaseXmlModel], field_name: str) -> str:
    for meta in model.model_fields[field_name].metadata:
        if isinstance(meta, XmlEntityInfo) and meta.path:
            return meta.path
    return field_name


def _read_required_str(
    model: type[BaseXmlModel], element: XmlElementReader, field_name: str
) -> str | None:
    child = element.pop_element(_wire_tag(model, field_name), model.__xml_search_mode__)
    if child is None:
        return None
    return child.pop_text() or ""


def _write_required_str(
    model: BaseXmlModel, element: XmlElementWriter, value: str, field_name: str
) -> None:
    child = element.make_element(tag=_wire_tag(type(model), field_name), nsmap=None)
    child.set_text(value)
    element.append_element(child)


RequiredStr = Annotated[
    str,
    XmlFieldValidator(_read_required_str),
    XmlFieldSerializer(_write_required_str),
]
"""A required, unconstrained `xs:string` element (XSD `minOccurs="1"`).

Use it for every such element so that an empty value round-trips as `""`.
"""


# ---------- out-of-schema fields ----------


class _Extension:
    """Field marker: TripIt emits this element, the published XSD doesn't declare it."""

    def __repr__(self) -> str:
        return "EXTENSION"


EXTENSION = _Extension()
"""Tag a field with `Annotated[T, EXTENSION]` when it is not in the XSD.

Extension fields are parsed on reads and kept by `to_xml()`, but they are left
out of `<Request>` payloads: the request schema rejects them, so echoing them
back would make a fetched object unusable for `replace_*`.
"""


def is_extension(field: FieldInfo) -> bool:
    """True if `field` is tagged `EXTENSION`."""
    return any(isinstance(meta, _Extension) for meta in field.metadata)


def without_extensions[ModelT: BaseXmlModel](model: ModelT) -> ModelT:
    """Return a copy of `model` with every `EXTENSION` field reset, recursively."""
    update: dict[str, Any] = {}
    for name, field in type(model).model_fields.items():
        value = getattr(model, name)
        if is_extension(field):
            update[name] = field.get_default(call_default_factory=True)
        elif isinstance(value, BaseXmlModel):
            update[name] = without_extensions(value)
        elif isinstance(value, list):
            update[name] = [
                without_extensions(item) if isinstance(item, BaseXmlModel) else item
                for item in value
            ]
    return model.model_copy(update=update)
