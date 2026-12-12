"""The picker offers only slides eligible for a new stain run."""

from core.lookups import Lookup, register

from .selectors import available

SLIDE_ORDER = ("part__case__number", "part__sequence", "block__number", "number", "pk")


def slide_label(slide):
    suffix = " (demonstration)" if slide.is_demonstration else ""
    return f"{slide.identifier}{suffix}"


register(
    Lookup(
        "stain-run-slides",
        lambda request: available(request.user),
        ("identifier",),
        SLIDE_ORDER,
        label=slide_label,
    )
)
