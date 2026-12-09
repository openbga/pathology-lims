"""The case stages this app adds (cases.status), after Accessioned: At grossing once a part is
grossed while others are not yet, and In histology once every part has its grossing record (the
blocks go on to have slides cut from them)."""

from django.db.models import Exists, OuterRef, Q

AT_GROSSING = "at_grossing"
AT_GROSSING_LABEL = "At grossing"
IN_HISTOLOGY = "in_histology"
IN_HISTOLOGY_LABEL = "In histology"


def not_grossed_parts():
    """Parts of the outer case (OuterRef("pk") on Case) without a grossing record."""
    from cases.models import Part

    return Part.objects.filter(case_id=OuterRef("pk"), grossing__isnull=True)


def grossed_parts():
    from cases.models import Part

    return Part.objects.filter(case_id=OuterRef("pk"), grossing__isnull=False)


def at_grossing():
    return Q(Exists(grossed_parts())) & Q(Exists(not_grossed_parts()))


def in_histology():
    return Q(Exists(grossed_parts())) & ~Q(Exists(not_grossed_parts()))


def register():
    from cases.status import register_stage

    register_stage(AT_GROSSING, AT_GROSSING_LABEL, at_grossing())
    register_stage(IN_HISTOLOGY, IN_HISTOLOGY_LABEL, in_histology())
