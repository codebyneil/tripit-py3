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
  `"2025-07-24"`→date, etc. Empty / self-closing elements (`<x/>`) coerce to
  `None`.

All entity IDs are opaque strings (XML carries no numeric type), so models use
plain `str` rather than any coercing alias.
"""

from typing import Any

from pydantic import ConfigDict
from pydantic.fields import FieldInfo
from pydantic_xml import BaseXmlModel
from pydantic_xml.model import SearchMode


class TripItModel(BaseXmlModel, search_mode=SearchMode.UNORDERED):
    """Base for every TripIt XML model. Strict, unordered, namespace-free."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        validate_assignment=False,
    )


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
