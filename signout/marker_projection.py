"""Freeze marker wording only inside an authorized report snapshot or its case lock.

The case sequence covers all saved changes on the selected side of sign-out,
including withdrawals and later excluded work. Only live heads supply wording.
Signed report readers always use the issued document.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from django.db.models import BooleanField, CharField, F, Func
from django.db.models.functions import Collate
from django.views.decorators.debug import sensitive_variables

from .models import MarkerResultRevision


@dataclass(frozen=True)
class Projection:
    markers: list[dict]
    revision: int
    recorded_at: datetime | None


def slide_state(field):
    """One exclusion rule for the editor, projection and database insert guard."""
    return Func(field, function="signout_marker_slide_state", output_field=CharField())


def choice_data(revision):
    if revision is None:
        return None
    return {"code": revision.code, "name": revision.name, "revision": revision.sequence}


@sensitive_variables()
def _frozen(row):
    stain = row.stain_revision.data["stain"]
    return {
        "part": row.letter,
        "output": row.output,
        "kind": stain["kind"],
        "code": stain["code"],
        "name": stain["name"],
        "revision": row.stain_revision.sequence,
        "choice": choice_data(row.choice_revision),
        "narrative": row.narrative,
        "intensity": row.intensity,
        "intensity_unit": row.intensity_unit,
        "proportion": row.proportion,
        "proportion_unit": row.proportion_unit,
        "recorder": row.recorder,
        "recorded_at": row.recorded_at.astimezone(UTC).isoformat(timespec="microseconds"),
    }


@sensitive_variables()
def project(case_id, *, completion_id=None):
    """One query, restricted to ordinary slides or one signed-case completion."""
    heads = MarkerResultRevision.objects.filter(case_id=case_id, successor=None)
    if completion_id is None:
        heads = heads.filter(slide__isnull=False).annotate(excluded=slide_state("slide_id"))
    else:
        heads = heads.filter(slide=None, completion_id=completion_id).annotate(
            excluded=~Func(
                "completion_id",
                function="signout_marker_completion_live",
                output_field=BooleanField(),
            )
        )
    rows = (
        heads.select_related("choice_revision", "stain_revision")
        .annotate(letter=F("part__designator"))
        .order_by("part__sequence", Collate("output", "C"))
    )
    markers = []
    revision, recorded_at = 0, None
    for row in rows:
        if row.case_sequence > revision:
            revision, recorded_at = row.case_sequence, row.recorded_at
        if not row.withdrawn and not row.excluded:
            markers.append(_frozen(row))
    return Projection(markers, revision, recorded_at)
