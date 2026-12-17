"""Cassette choices for the processing roster, restricted to eligible bench material."""

from core.lookups import Lookup, register

from .pages import block_label
from .selectors import available

register(
    Lookup(
        "processing-cassettes",
        lambda request: available(request.user),
        ("identifier",),
        ("part__case__number", "part__sequence", "number"),
        label=block_label,
    )
)
