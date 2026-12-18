"""Post-issue work from signed findings. The calling page notes protected reads."""

from dataclasses import astuple, dataclass
from datetime import datetime
from typing import NamedTuple

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models import BooleanField, Exists, F, Func, OuterRef, Q, Subquery, Value
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.models import User
from cases.models import Case, CaseCorrection, CorrectionKind
from cases.selectors import readable_cases
from core.concurrency import one_reading
from core.patient_information import may_view
from custody.material import valid_id
from patients.merging import linked_patient_ids
from reports import amendments, referrals
from reports.models import AmendmentRevision, ReportVersion, VersionKind

from .models import CorrelationKind, CorrelationOutcome, CorrelationReview, CorrelationRow
from .permissions import can_correlate


@dataclass(frozen=True)
class Version:
    pk: int
    number: str
    signed_at: datetime


@dataclass(frozen=True, repr=False)
class Side:
    case_id: int
    number: str
    patient_id: int
    is_demonstration: bool
    received_at: datetime
    origin: Version
    source: Version
    latest: Version
    draft_id: int | None = None
    draft_revision: int | None = None
    amendment_blocked: bool = False


@dataclass(frozen=True, repr=False)
class Entry:
    pk: int
    number: int
    recorded_at: datetime
    recorder: str
    outcome: CorrelationOutcome
    cause: str
    affects_care: bool | None
    reason: str
    trigger_source: Version
    peer_source: Version
    trigger_patient_id: int
    peer_patient_id: int
    draft_id: int | None
    target: Version | None
    issued: Version | None
    replacement: Version | None


@dataclass(frozen=True, repr=False)
class Trigger:
    trigger: Side
    current: bool
    peers: tuple[CorrelationRow, ...]


@dataclass(frozen=True, repr=False)
class Review:
    trigger: Side
    peer: Side
    kind: CorrelationKind
    current: bool
    evidence: str
    can_amend: bool
    history: tuple[Entry, ...]

    @property
    def head(self):
        return self.history[0] if self.history else None


def _reader(user):
    if not isinstance(user, User) or not valid_id(user.pk):
        raise PermissionDenied
    current = User.objects.only("pk", "is_active", "client_id").filter(pk=user.pk).first()
    if current is None or not can_correlate(current):
        raise PermissionDenied
    return current


def _rows(user, *, triggers=False):
    """Use the same projection and calendar boundary as the PostgreSQL insert guard."""
    scope = readable_cases(user)
    rows = CorrelationRow.objects.filter(trigger_case_id__in=scope, peer_id__isnull=triggers)
    if triggers:
        # Even the existence of retired work requires access to a recorded peer.
        visible = CorrelationReview.objects.filter(
            trigger_id=OuterRef("trigger_id"), peer_case_id__in=scope
        )
        return rows.filter(Q(eligible=True) | Exists(visible)).annotate(current=F("eligible"))
    in_range = Func(
        F("kind"),
        F("signed_at"),
        F("peer_received_at"),
        Value(settings.TIME_ZONE),
        function="cytology_correlation_in_range",
        output_field=BooleanField(),
    )
    return (
        rows.filter(peer_case_id__in=scope)
        .alias(in_range=in_range)
        .annotate(current=Q(eligible=True, in_range=True))
    )


def correlation_rows(user, queue="open"):
    """One pending pair in Open or one trigger (including retired history) in All."""
    user = _reader(user)
    if queue == "all":
        return _rows(user, triggers=True).order_by("-signed_at", "trigger_id")
    if queue != "open":
        return _rows(user).none()
    return (
        _rows(user)
        .filter(current=True, review_id__isnull=True)
        .order_by("signed_at", "trigger_id", "kind", "peer_id")
    )


class _Draft(NamedTuple):
    pk: int
    revision: int
    head_id: int
    category_id: int
    category_revision: int
    active_revision: int
    active: bool
    restricted: bool


def _drafts(user, source_ids):
    """Only metadata for this reader's draft on each exact shared source."""
    heads = (
        AmendmentRevision.objects.filter(draft__target_id__in=source_ids, draft__opened_by=user)
        .order_by("draft_id", "-revision")
        .distinct("draft_id")
        .values_list(
            "draft__target_id",
            "draft_id",
            "revision",
            "pk",
            "category_id",
            "category_revision",
            "category__revision",
            "category__is_active",
            "has_identity",
            "referral_source_id",
        )
    )
    return {
        target: _Draft(*facts, identity or referral is not None)
        for target, *facts, identity, referral in heads
    }


@dataclass(frozen=True, repr=False)
class _State:
    side: Side
    revision: int
    case_type_id: int
    case_kind: str
    move_id: int | None
    draft: _Draft | None


def _sides(user, origins, *, drafts=False):
    """Read selected version keys and times only. Every origin was scoped in _rows."""
    moves = CaseCorrection.objects.filter(
        case_id=OuterRef("pk"), kind=CorrectionKind.MOVE, merge_id=None
    ).order_by("-sequence")
    versions = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    sources = versions.filter(kind__in=[VersionKind.ORIGINAL, VersionKind.AMENDMENT])
    cases = (
        Case.objects.filter(pk__in=origins)
        .annotate(
            move_id=Subquery(moves.values("pk")[:1]),
            latest_id=Subquery(versions.values("pk")[:1]),
            source_id=Subquery(sources.values("pk")[:1]),
        )
        .values_list(
            "pk",
            "number",
            "patient_id",
            "is_demonstration",
            "received_at",
            "revision",
            "case_type_id",
            "case_type__kind",
            "move_id",
            "source_id",
            "latest_id",
            named=True,
        )
    )
    by_case = {c.pk: c for c in cases}
    keys = set(origins.values()) | {key for c in cases for key in (c.source_id, c.latest_id)}
    issued = {
        pk: Version(pk, number, at)
        for pk, number, at in ReportVersion.objects.filter(pk__in=keys).values_list(
            "pk", "number", "signed_at"
        )
    }
    source_ids = {c.source_id for c in cases}
    owned = _drafts(user, source_ids) if drafts else {}
    blocked = set()
    if drafts and not may_view(user):
        # As on the Amendments worklist, check the latest saved revision and the
        # target's current referral status without reading proposed values.
        blocked = referrals.requiring_review(ReportVersion.objects.filter(pk__in=source_ids))
        blocked.update(pk for pk, draft in owned.items() if draft.restricted)
    for case_id, origin in origins.items():
        c = by_case[case_id]
        draft = owned.get(c.source_id)
        side = Side(
            c.pk,
            c.number,
            c.patient_id,
            c.is_demonstration,
            c.received_at,
            issued[origin],
            issued[c.source_id],
            issued[c.latest_id],
            draft.pk if draft else None,
            draft.revision if draft else None,
            c.source_id in blocked,
        )
        yield _State(side, c.revision, c.case_type_id, c.case_type__kind, c.move_id, draft)


@one_reading()
def trigger(user, trigger_id):
    user = _reader(user)
    if not valid_id(trigger_id):
        return None
    row = _rows(user, triggers=True).filter(trigger_id=trigger_id).first()
    if row is None:
        return None
    (state,) = _sides(user, {row.trigger_case_id: row.trigger_id})
    peers = (
        _rows(user)
        .filter(trigger_id=trigger_id)
        .filter(Q(current=True) | Q(review_id__isnull=False))
        .order_by("-current", "kind", "peer_received_at", "peer_id")
    )
    return Trigger(state.side, row.current, tuple(peers))


def _take_version(entry, path):
    pk = entry.pop(f"{path}__pk")
    number = entry.pop(f"{path}__number")
    signed_at = entry.pop(f"{path}__signed_at")
    return Version(pk, number, signed_at) if pk else None


@sensitive_variables()
def _history(row, *, head_only=False):
    """A competing replacement is never evidence that this review's draft was issued."""
    entries = CorrelationReview.objects.filter(
        trigger_id=row.trigger_id, peer_id=row.peer_id
    ).order_by("-number")
    if head_only:
        entries = entries[:1]
    for entry in entries.values(
        "pk",
        "number",
        "recorded_at",
        "recorder",
        "outcome",
        "cause",
        "affects_care",
        "reason",
        "trigger_patient_id",
        "peer_patient_id",
        "draft_id",
        "draft__target__replaced_by__amendment_revision__draft_id",
        *(
            f"{path}__{field}"
            for path in (
                "trigger_source",
                "peer_source",
                "draft__target",
                "draft__target__replaced_by",
            )
            for field in ("pk", "number", "signed_at")
        ),
    ):
        draft = entry.pop("draft_id")
        same = entry.pop("draft__target__replaced_by__amendment_revision__draft_id") == draft
        replacement = _take_version(entry, "draft__target__replaced_by")
        yield Entry(
            outcome=CorrelationOutcome(entry.pop("outcome")),
            trigger_source=_take_version(entry, "trigger_source"),
            peer_source=_take_version(entry, "peer_source"),
            draft_id=draft,
            target=_take_version(entry, "draft__target"),
            issued=replacement if same else None,
            replacement=replacement if not same else None,
            **entry,
        )


@dataclass(frozen=True, repr=False)
class _Pair:
    trigger: _State
    peer: _State
    family: tuple[int, ...]
    kind: CorrelationKind
    head_id: int | None
    can_amend: bool

    def evidence(self, actor):
        # No context, including the two historical patient keys, leaves the server.
        return salted_hmac(
            "cytology.correlation",
            repr((actor.pk, settings.TIME_ZONE, astuple(self))),
            algorithm="sha256",
        ).hexdigest()


def _pair(user, row):
    allowed = row.current and amendments.can_amend(user)
    left, right = _sides(
        user,
        {row.trigger_case_id: row.trigger_id, row.peer_case_id: row.peer_id},
        drafts=allowed,
    )
    family = linked_patient_ids(user, left.side.patient_id) if row.current else ()
    return _Pair(left, right, family, CorrelationKind(row.kind), row.review_id, allowed)


@one_reading()
@sensitive_variables()
def review(user, trigger_id, peer_id):
    user = _reader(user)
    if not valid_id(trigger_id) or not valid_id(peer_id):
        return None
    row = _rows(user).filter(trigger_id=trigger_id, peer_id=peer_id).first()
    if row is None or (not row.current and row.review_id is None):
        return None
    pair = _pair(user, row)
    return Review(
        pair.trigger.side,
        pair.peer.side,
        pair.kind,
        row.current,
        pair.evidence(user) if row.current else "",
        pair.can_amend,
        tuple(_history(row)),
    )
