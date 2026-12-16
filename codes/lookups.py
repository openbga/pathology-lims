"""The concepts staff may choose when they code a part's site or a diagnosis: active concepts of
active code systems, shared by the lookup's answers and the form's validation."""

from core.lookups import Lookup, register, staff

from .models import Concept


def choosable_concepts():
    return Concept.objects.filter(is_active=True, system__is_active=True).select_related("system")


def concept_label(concept):
    return f"{concept.code} · {concept.display} ({concept.system.name})"


register(
    Lookup(
        "active-concepts",
        staff(lambda request: choosable_concepts()),
        ("code", "display", "system__name"),
        ("system__name", "code", "pk"),
        label=concept_label,
    )
)
