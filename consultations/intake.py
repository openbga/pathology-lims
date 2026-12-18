"""Validation and recording inside cases.services.accession_receipt's transaction."""

import datetime
import hashlib
import json
import unicodedata
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence

from django.core.exceptions import ValidationError
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from cases.services import PartError, _flag, _pk
from catalog.models import Stain, StainRevision
from core.audit import record_event
from custody import events
from custody.models import Action, Location, LocationRevision
from histology.microtomy import MAX_SLIDE_NUMBER
from histology.models import Block, Slide, SlideKind
from histology.services import MAX_BLOCK_NUMBER
from jobs.locks import share_lock

from . import selectors
from .models import (
    DIAGNOSIS_LIMIT,
    PROTECTED_FIELDS,
    ReceiptKind,
    ReceiptLine,
    ReceiptRevision,
    SourceRevision,
)

REQUIRED = "Record the referring laboratory, pathologist, outside number, diagnosis and items."
WRONG_KIND = "Review the case type before recording outside material."
RETRY_CHANGED = "This accession form was already used for a different request."
LOCATION_CHANGED = "Choose a current location inside the laboratory."
ITEM_KEYS = {
    "key",
    "kind",
    "part_sequence",
    "parent_key",
    "stain_revision",
    "unmarked",
    *PROTECTED_FIELDS,
}
PARTY_KEYS = {
    "client_id",
    "client_revision",
    "site_id",
    "site_revision",
    "clinician_id",
    "clinician_revision",
    "affiliation_id",
    "affiliation_revision",
}


class ItemError(ValidationError):
    """A refusal indexed in the submitted item order, from zero."""

    def __init__(self, index, error):
        self.index = index
        self.error = error
        super().__init__(error.error_dict if hasattr(error, "error_dict") else error.messages)


@sensitive_variables()
def _verbatim(name, value, limit, *, optional=False, multiline=False):
    if optional and value == "":
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError({name: "Enter the wording as supplied."})
    if len(value) > limit:
        raise ValidationError({name: f"Use at most {limit} characters."})
    allowed = "\r\n\t" if multiline else ""
    if any(unicodedata.category(c) in {"Cc", "Cs"} and c not in allowed for c in value):
        raise ValidationError({name: "Remove unsupported characters."})
    return value


def outside_number(value):
    number = _verbatim("submitter_reference", value, 60)
    if number != number.strip():
        raise ValidationError({"submitter_reference": "Remove spaces before or after the number."})
    return number


@sensitive_variables()
def diagnosis_text(value):
    return _verbatim("diagnosis", value, DIAGNOSIS_LIMIT, multiline=True)


@sensitive_variables()
def transcription(values):
    typed = {
        name: _verbatim(
            name,
            values.get(name, ""),
            ReceiptRevision._meta.get_field(name).max_length,
            optional=True,
            multiline=True,
        )
        for name in PROTECTED_FIELDS
    }
    typed["unmarked"] = _flag("unmarked", values.get("unmarked", False))
    if bool(typed["marking"]) == typed["unmarked"]:
        raise ValidationError({"marking": "Enter the marking or confirm that this item has none."})
    return typed


def party_keys(values):
    if (
        not isinstance(values, Mapping)
        or set(values) != PARTY_KEYS
        or any(
            not (key in {"site_id", "site_revision"} and value is None)
            and (type(value) is not int or not 1 <= value < 2**63)
            for key, value in values.items()
        )
        or (values["site_id"] is None) != (values["site_revision"] is None)
    ):
        raise ValidationError({"ordering_clinician": selectors.REVIEW_PARTY})
    return dict(values)


def check_party(actor, party, client_id, site_id, clinician_id):
    # The accession/correction writer holds the organization, site, clinician and links.
    if party != selectors.source_party(actor, client_id, site_id, clinician_id):
        raise ValidationError({"ordering_clinician": selectors.REVIEW_PARTY})


@sensitive_variables()
def _item(values, part_count):
    if not isinstance(values, Mapping) or values.keys() - ITEM_KEYS:
        raise ValidationError("Give each item using the supported fields.")
    key = _verbatim("key", values.get("key"), 64)
    parent = _verbatim("parent_key", values.get("parent_key", ""), 64, optional=True)
    sequence = values.get("part_sequence")
    if type(sequence) is not int or not 1 <= sequence <= part_count:
        raise ValidationError({"part_sequence": "Choose a group of this case."})
    kind = values.get("kind")
    if not isinstance(kind, str) or kind not in ReceiptKind.values:
        raise ValidationError({"kind": "Choose the kind of item received."})
    stain = _pk(values.get("stain_revision"), StainRevision, "stain_revision", optional=True)
    if kind != ReceiptKind.SLIDE and (stain or parent):
        raise ValidationError({"kind": "Only a slide can name a parent block or local request."})
    return {
        "key": key,
        "part_sequence": sequence,
        "parent_key": parent,
        "kind": kind,
        "stain_revision": stain,
        **transcription(values),
    }


@sensitive_variables()
def prepare(values, rows):
    """Resolve the roster before taking a number. Never infer a missing physical parent."""
    if not isinstance(values, Mapping) or values.keys() - {
        "diagnosis",
        "party",
        "location_revision",
        "items",
    }:
        raise ValidationError({"consultation": REQUIRED})
    roster = values.get("items")
    if (
        not isinstance(roster, Sequence)
        or isinstance(roster, (str, bytes, bytearray))
        or not roster
    ):
        raise ValidationError({"items": "Record at least one received item."})
    items = []
    keys = {}
    counts = Counter()
    for index, raw in enumerate(roster):
        try:
            item = _item(raw, len(rows))
            key, kind = item["key"], item["kind"]
            sequence, parent = item["part_sequence"], item["parent_key"]
            if key in keys:
                raise ValidationError({"key": "Each item needs a separate row."})
            keys[key] = (sequence, kind)
            counts[sequence, kind, parent] += 1
            if kind == ReceiptKind.TISSUE and counts[sequence, kind, parent] > 1:
                raise ValidationError({"part_sequence": "Give each container a separate group."})
            limit = MAX_BLOCK_NUMBER if kind == ReceiptKind.BLOCK else MAX_SLIDE_NUMBER
            if counts[sequence, kind, parent] > limit:
                raise ValidationError({"part_sequence": "There are too many items in this group."})
            items.append(item)
        except ValidationError as exc:
            raise ItemError(index, exc) from exc
    groups = {item["part_sequence"] for item in items}
    for index, item in enumerate(items):
        if parent := item["parent_key"]:
            if keys.get(parent) != (item["part_sequence"], ReceiptKind.BLOCK):
                raise ItemError(
                    index, ValidationError({"parent_key": "Choose a block in this group."})
                )
    for index, row in enumerate(rows):
        sequence = index + 1
        if sequence not in groups:
            raise PartError(index, ValidationError("Record an item in this group."))
        tissue = counts[sequence, ReceiptKind.TISSUE, ""] == 1
        if row["container_label"] or row["containers"] not in (None, 1 if tissue else None):
            raise PartError(index, ValidationError("Use the received items for labels and counts."))
        row["containers"] = 1 if tissue else None
        check_group(row, index)
    return {
        "diagnosis": diagnosis_text(values.get("diagnosis")),
        "party": party_keys(values.get("party")),
        "location_revision": _pk(
            values.get("location_revision"), LocationRevision, "location_revision"
        ),
        "items": items,
    }


def check_group(values, index):
    if values["containers"] is None:
        for name in ("pieces", "removed_at", "fixed_at"):
            if values[name] is not None:
                raise PartError(
                    index, ValidationError({name: "This group has no tissue container."})
                )


def _date(value):
    if isinstance(value, datetime.datetime) and value.utcoffset() is not None:
        value = value.astimezone(datetime.UTC)
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    raise TypeError


@sensitive_variables()
def submission_digest(*, files, **values):
    """A private comparison only. Include ordered file contents, never uploaded names."""
    if isinstance(issue := values.get("deficiency"), dict):
        from requisitions.services import _text

        # Use the same note and case-level default as requisitions.prepare_intake.
        values["deficiency"] = {
            "part_sequence": None,
            **issue,
            "note": _text("note", issue.get("note")),
        }
    try:
        payload = json.dumps(
            {
                **values,
                "files": [
                    (item.extension, hashlib.sha256(item.data).hexdigest()) for item in files
                ],
            },
            sort_keys=True,
            default=_date,
        )
    except TypeError, AttributeError, ValueError, OverflowError:
        raise ValidationError("Review the accession fields and files.") from None
    return salted_hmac("consultations.accession", payload, algorithm="sha256").hexdigest()


def check_retry(case_id, digest):
    saved = (
        SourceRevision.objects.filter(consultation_id=case_id, sequence=1)
        .values_list("submission_digest", flat=True)
        .first()
    )
    if not constant_time_compare(saved or "", digest or ""):
        raise ValidationError(RETRY_CHANGED)


def hold_material(actor, intake):
    """Follow the catalog locks with the receiving location, before counters."""
    requested = {row["stain_revision"] for row in intake["items"] if row["stain_revision"]}
    if requested:
        ids = list(
            StainRevision.objects.filter(pk__in=requested).values_list("stain_id", flat=True)
        )
        share_lock(Stain, ids)
        offered = set(
            StainRevision.objects.filter(stain_id__in=ids, stain__is_active=True)
            .order_by("stain_id", "-sequence")
            .distinct("stain_id")
            .values_list("pk", flat=True)
        )
        for index, item in enumerate(intake["items"]):
            if item["stain_revision"] and item["stain_revision"] not in offered:
                raise ItemError(
                    index, ValidationError({"stain_revision": "Review the current stain."})
                )
    location = intake["location_revision"]
    ids = LocationRevision.objects.filter(pk=location).values_list("location_id", flat=True)
    share_lock(Location, ids)
    if not selectors.intake_locations(actor).filter(pk=location).exists():
        raise ValidationError({"location_revision": LOCATION_CHANGED})


@sensitive_variables()
def save_source(
    actor, case, party, diagnosis, *, digest="", reason="", prior=None, correction=None
):
    revision = SourceRevision.objects.create(
        consultation_id=case.pk,
        actor=actor,
        sequence=prior.sequence + 1 if prior else 1,
        previous=prior,
        reference=case.submitter_reference,
        diagnosis=diagnosis,
        reason=reason,
        submission_digest=digest,
        correction=correction,
        **party,
    )
    record_event(
        actor=actor,
        action="consultation.source",
        obj=revision,
        reason=reason,
        after={
            "case": case.pk,
            "sequence": revision.sequence,
            "previous": revision.previous_id,
            "correction": revision.correction_id,
            "client": revision.client_id,
            "site": revision.site_id,
            "clinician": revision.clinician_id,
            "affiliation": revision.affiliation_id,
        },
    )
    return revision


@sensitive_variables()
def save_transcription(actor, line, words, *, prior=None, reason=""):
    row = ReceiptRevision.objects.create(
        line=line,
        actor=actor,
        previous=prior,
        sequence=prior.sequence + 1 if prior else 1,
        reason=reason,
        unmarked=words["unmarked"],
        **{name: words[name] for name in PROTECTED_FIELDS},
    )
    record_event(
        actor=actor,
        action="consultation.transcribed",
        obj=row,
        reason=reason,
        after={
            "line": line.pk,
            "sequence": row.sequence,
            "previous": row.previous_id,
            "unmarked": row.unmarked,
        },
    )
    return row


@sensitive_variables()
def register(actor, case, parts, intake, digest):
    """The transaction owns this new case. Number blocks first for forward references.

    The receipt order stays exactly as entered. Every physical object starts its
    own custody chain. The original receipt time is independent of that placement.
    """
    save_source(actor, case, intake["party"], intake["diagnosis"], digest=digest)
    blocks = {}
    numbers = Counter()
    for item in intake["items"]:
        if item["kind"] == ReceiptKind.BLOCK:
            part = parts[item["part_sequence"] - 1]
            numbers[part.pk] += 1
            blocks[item["key"]] = Block.objects.create(
                part=part, number=numbers[part.pk], received=True, content_note="", created_by=actor
            )
    numbers.clear()
    for sequence, item in enumerate(intake["items"], 1):
        part = parts[item["part_sequence"] - 1]
        line = ReceiptLine(
            consultation_id=case.pk,
            sequence=sequence,
            part=part,
            kind=item["kind"],
            received_at=case.received_at,
            received_by_id=case.received_by_id,
            actor=actor,
        )
        if line.kind == ReceiptKind.BLOCK:
            line.block = blocks[item["key"]]
        elif line.kind == ReceiptKind.SLIDE:
            parent = item["parent_key"]
            numbers[part.pk, parent] += 1
            line.slide = Slide.objects.create(
                part=part,
                block=blocks.get(parent),
                number=numbers[part.pk, parent],
                kind=SlideKind.RECEIVED,
                cut_at=None,
                cut_by=None,
                stain_revision_id=item["stain_revision"],
            )
        line.placement = events.append(
            actor=actor,
            case_id=case.pk,
            kind=line.material_kind,
            item_id=line.item_id,
            action=Action.PLACED,
            seen=events.position(case.pk, line.material_kind, line.item_id),
            destination_id=intake["location_revision"],
            handler_id=actor.pk,
            submission_id=uuid.uuid4(),
        )
        line.save()
        record_event(
            actor=actor,
            action="consultation.received",
            obj=line,
            after={
                "case": case.pk,
                "part": part.pk,
                "kind": line.kind,
                "item": line.item_id,
                "placement": line.placement_id,
                "sequence": sequence,
            },
        )
        save_transcription(actor, line, item)
