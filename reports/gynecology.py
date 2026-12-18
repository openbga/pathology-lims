"""Gynecologic findings frozen at release. Only project reads a screening.

The signing service checks coverage and the route in the same reading, then
again under lock. Later documents carry the original roster and review. Each
corrected choice carries its own attribution, independent of that review.
"""

import re
from datetime import datetime
from itertools import groupby

from django.views.decorators.debug import sensitive_variables

from core.concurrency import one_reading
from cytology.gynecology import PREPARATION_CHOICES
from histology.models import slide_code

from . import cytology
from .models import VersionKind, version_number

FORMAT = "pl.gynecology/1"
PREPARATIONS = dict(PREPARATION_CHOICES)
ROUTES = ("direct", "confirmation")


@sensitive_variables()
def choice(revision):
    """Allow only the selected revision's report facts, never the reason for an edit."""
    return {
        "choice_id": revision.choice_id,
        "revision_id": revision.pk,
        "sequence": revision.sequence,
        "code": revision.code,
        "wording": revision.wording,
        "is_negative": revision.is_negative,
        "allow_release": revision.allow_release,
    }


@one_reading()
@sensitive_variables()
def project(case_id, *, screen_id, route, interpretation_id):
    """The reviewed final interpretation and the original screener's checked roster."""
    from catalog.models import GynecologyChoiceRevision
    from cytology.models import GynecologyScreen

    screen = (
        GynecologyScreen.objects.filter(pk=screen_id, case_id=case_id)
        .select_related("history")
        .only(
            "recorded_by_id",
            "recorder",
            "recorded_at",
            "interpretation_id",
            "adequacies",
            "history__preparations",
        )
        .first()
    )
    if screen is None or screen.interpretation_id is None or route not in ROUTES:
        raise ValueError
    revisions = GynecologyChoiceRevision.objects.only(
        "choice_id", "sequence", "code", "wording", "is_negative", "allow_release"
    ).in_bulk({interpretation_id, *screen.adequacies.values()})
    slides = screen.slides.order_by("part__sequence", "number").values_list(
        "part_id",
        "part_revision",
        "part__designator",
        "slide_id",
        "number",
        "revision",
        named=True,
    )
    try:
        return _section(screen, route, revisions, slides, interpretation_id)
    except KeyError:
        raise ValueError from None


@sensitive_variables()
def _section(screen, route, revisions, slides, interpretation_id):
    from .content import local_instant

    parts = []
    for part_id, group in groupby(slides, key=lambda row: row.part_id):
        rows = list(group)
        first = rows[0]
        letter = first.part__designator
        key = str(part_id)
        parts.append(
            {
                "part_id": part_id,
                "part_revision": first.part_revision,
                "designator": letter,
                "preparation": PREPARATIONS[screen.history.preparations[key]],
                "adequacy": choice(revisions[screen.adequacies[key]]),
                "slides": [
                    {
                        "slide_id": row.slide_id,
                        "number": row.number,
                        "revision": row.revision,
                        "code": slide_code(letter, None, row.number),
                    }
                    for row in rows
                ],
            }
        )
    if not parts or len(parts) != len(screen.adequacies):
        raise ValueError
    return {
        "format": FORMAT,
        "screen_id": screen.pk,
        "screener": {"id": screen.recorded_by_id, "name": screen.recorder},
        "screened_at": local_instant(screen.recorded_at),
        "route": route,
        "interpretation": choice(revisions[interpretation_id]),
        "parts": parts,
    }


@sensitive_variables()
def diagnoses(section):
    """The ordinary grouped finding consumed by the previous-case reader."""
    return [
        {
            "parts": [part["designator"] for part in section["parts"]],
            "diagnosis": section["interpretation"]["wording"],
            "microscopic": "",
            "comment": "",
        }
    ]


@sensitive_variables()
def attribute(section, changes, attribution):
    """A later signature credits only the new replacements made in this issue."""
    interpretation = section["interpretation"]
    if "Interpretation" in changes:
        interpretation = interpretation | attribution
    parts = [
        part | {"adequacy": part["adequacy"] | attribution}
        if f"Adequacy ({part['designator']})" in changes
        else part
        for part in section["parts"]
    ]
    return {**section, "interpretation": interpretation, "parts": parts}


def _integer(value):
    return type(value) is int and value > 0


def _actor(row):
    return row.keys() == {"id", "name"} and _integer(row["id"]) and bool(row["name"].strip())


def _instant(value):
    from .content import INSTANT_FORM

    if not re.fullmatch(INSTANT_FORM, value):
        raise ValueError
    return datetime.fromisoformat(value)


@sensitive_variables()
def _check_choice(row, *, original, adequacy=False):
    from .content import iso_instant

    keys = {
        "choice_id",
        "revision_id",
        "sequence",
        "code",
        "wording",
        "is_negative",
        "allow_release",
    }
    if not original and "corrected_in" in row:
        keys |= cytology.CORRECTION
        if (
            not row["recorder"].strip()
            or not row["corrected_in"].strip()
            or row["recorded_at"] != iso_instant(_instant(row["recorded_at"]))
        ):
            raise ValueError
    if (
        row.keys() != keys
        or not all(_integer(row[key]) for key in ("choice_id", "revision_id", "sequence"))
        or not row["code"].strip()
        or not row["wording"].strip()
        or type(row["is_negative"]) is not bool
        or type(row["allow_release"]) is not bool
        or (row["allow_release"] and not row["is_negative"])
        or (adequacy and row["is_negative"])
    ):
        raise ValueError


@sensitive_variables()
def _check_roster(parts, *, original):
    slides = set()
    for part in parts:
        if (
            part.keys()
            != {"part_id", "part_revision", "designator", "preparation", "adequacy", "slides"}
            or not _integer(part["part_id"])
            or not _integer(part["part_revision"])
            or part["preparation"] not in PREPARATIONS.values()
            or not isinstance(part["slides"], list)
            or not part["slides"]
        ):
            raise ValueError
        _check_choice(part["adequacy"], original=original, adequacy=True)
        previous = 0
        for row in part["slides"]:
            if (
                row.keys() != {"slide_id", "number", "revision", "code"}
                or not all(_integer(row[key]) for key in ("slide_id", "number", "revision"))
                or row["slide_id"] in slides
                or row["number"] <= previous
                or row["code"] != slide_code(part["designator"], None, row["number"])
            ):
                raise ValueError
            previous = row["number"]
            slides.add(row["slide_id"])


@sensitive_variables()
def check_document(document, target, *, workflow):
    """Verify the frozen section before it can supply shared fields for a later issue."""
    if workflow != ("gynecology" in document):
        raise ValueError
    if not workflow:
        return
    section = document["gynecology"]
    review = section["review"]
    parts = section["parts"]
    active = [part["designator"] for part in document["parts"] if not part.get("rejected")]
    original = target.kind == VersionKind.ORIGINAL
    direct = section["route"] == "direct"
    if (
        "cytology" in document
        or section.keys()
        != {
            "format",
            "route",
            "screen_id",
            "screener",
            "screened_at",
            "interpretation",
            "parts",
            "review",
        }
        or section["format"] != FORMAT
        or section["route"] not in ROUTES
        or not _integer(section["screen_id"])
        or not _actor(section["screener"])
        or review.keys() != {"version", "signer", "signed_at"}
        or not _actor(review["signer"])
        or direct != (section["screener"]["id"] == review["signer"]["id"])
        or review["version"] != version_number(document["case"]["number"], 1)
        or _instant(section["screened_at"]) > _instant(review["signed_at"])
        or not isinstance(parts, list)
        or not parts
        or [row["designator"] for row in parts] != active
        or len({row["part_id"] for row in parts}) != len(parts)
        or document["diagnoses"] != diagnoses(section)
    ):
        raise ValueError
    if original and (
        review != cytology.review(target.number, document["signature"])
        or (direct and not section["interpretation"]["allow_release"])
    ):
        raise ValueError
    _check_choice(section["interpretation"], original=original)
    _check_roster(parts, original=original)
