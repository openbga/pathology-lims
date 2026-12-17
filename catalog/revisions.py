"""A stain's revisions: what a stain was after each saved change.

catalog.services calls `freeze` at the end of every change to a stain, under the stain's row lock.
When what the stain is (`content`) differs from its latest revision, a new revision is written
with the next number; a change that alters nothing a slide or an order depends on (retiring the
stain, moving the default mark) writes none. A revision is never changed or deleted (migration
0005), so nothing needs to know whether a stain is in use: a slide or an order keeps the revision
that was current when it was made, and reads what it was made against from it.

Keep the exact pl.stain-revision/1 format and digest when there are no marker details.
With any such detail, /2 adds all three fields. Clearing the last one returns to /1 in a
new revision. Both use the same canonical UTF-8 encoding as catalog migration 0006.
"""

import hashlib
import json
from dataclasses import dataclass

from django.db.models import Max

from .models import MARKER_FIELDS, StainKind, StainRevision

FORMAT = "pl.stain-revision/1"
MARKER_FORMAT = "pl.stain-revision/2"


def content(stain):
    """The stain as it stands, read by the caller under its row lock."""
    data = {
        "format": FORMAT,
        "stain": {
            "id": stain.pk,
            "code": stain.code,
            "name": stain.name,
            "kind": stain.kind,
            "needs_control": stain.needs_control,
            "note": stain.note,
        },
    }
    marker = {field: getattr(stain, field) for field in MARKER_FIELDS}
    if any(marker.values()):
        data["format"] = MARKER_FORMAT
        data["stain"].update(marker)
    return data


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def checksum(data):
    return hashlib.sha256(canonical(data).encode("utf-8")).hexdigest()


def latest_revision(stain):
    """The stain's newest revision, or None (a stain always has one once its creation commits)."""
    return (
        StainRevision.objects.filter(stain_id=getattr(stain, "pk", stain))
        .order_by("-sequence")
        .first()
    )


def freeze(stain, *, actor, reason=""):
    """Write a new revision of `stain` when what it is differs from its latest revision. Call it
    with `stain` as saved under its row lock (SELECT ... FOR UPDATE), in the change's transaction;
    the latest revision is read here, after the lock. Returns the new revision, or None when
    nothing a slide or an order depends on changed.

    Internal to catalog.services, which checks the account's role first: `freeze` checks none.
    Other apps change a stain only through create_stain and update_stain."""
    now = content(stain)
    latest = latest_revision(stain)
    if latest is not None and latest.data == now:
        return None
    last = stain.revisions.aggregate(last=Max("sequence"))["last"] or 0
    return StainRevision.objects.create(
        stain=stain,
        sequence=last + 1,
        data=now,
        data_sha256=checksum(now),
        reason=(reason or "").strip(),
        created_by=actor,
    )


@dataclass(frozen=True)
class FrozenStain:
    """A stain as one revision froze it. `stain_id` is the Stain it is in every revision."""

    stain_id: int
    sequence: int
    code: str
    name: str
    kind: str
    kind_label: str
    needs_control: bool
    note: str
    clone: str = ""
    supplier: str = ""
    protocol_note: str = ""


def frozen(revision):
    """`revision` (a StainRevision) read as the FrozenStain it holds."""
    stain = revision.data["stain"]
    kind = stain["kind"]
    return FrozenStain(
        stain_id=stain["id"],
        sequence=revision.sequence,
        code=stain["code"],
        name=stain["name"],
        kind=kind,
        kind_label=StainKind(kind).label if kind in StainKind.values else kind,
        needs_control=stain["needs_control"],
        note=stain["note"],
        **{field: stain.get(field, "") for field in MARKER_FIELDS},
    )
