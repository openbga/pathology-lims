"""Local history in the diagnosis editor, with a narrower projection than a report reader."""

from dataclasses import dataclass, replace

from django.core import signing
from django.db import transaction
from django.db.models import Case as DatabaseCase
from django.db.models import CharField, Exists, F, Func, JSONField, OuterRef, Q, Subquery, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Coalesce
from django.http import Http404
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import holding
from cases.models import Case, CaseCorrection, CorrectionKind
from cases.selectors import open_cases, readable_cases
from catalog.models import CaseKind
from core import access, reveal_confirmation
from core.models import AccessKind
from core.patient_information import may_view
from patients.merging import linked_patient_ids
from reports.models import ReportVersion, VersionKind
from reports.selectors import may_read_content

from .models import Assignment
from .permissions import can_take

OPEN_SALT = "signout.previous_case.open"
RECORDED_OPEN_SALT = "signout.previous_case.open.recorded"
OPEN_MAX_AGE = 60 * 60
UNAVAILABLE = "This previous-case link is out of date. Reopen the diagnosis page to check it."


@dataclass(frozen=True)
class CasePeer:
    pk: int
    number: str
    patient_id: int
    received_at: object
    is_demonstration: bool
    case_kind: str
    case_type_id: int
    revision: int
    correction_id: int | None
    move_id: int | None
    version_id: int | None

    @property
    def order(self):
        return self.received_at, self.pk

    @property
    def binding(self):
        return (
            self.pk,
            self.patient_id,
            self.case_type_id,
            self.case_kind,
            self.revision,
            self.correction_id,
            self.version_id,
        )


@dataclass(frozen=True)
class PreviousCase:
    case: CasePeer
    claim: str
    signed: bool


@dataclass(frozen=True)
class PreviousCases:
    anchor: CasePeer
    rows: tuple[PreviousCase, ...]


@dataclass(frozen=True)
class DiagnosisFinding:
    parts: tuple[str, ...]
    wording: str


@dataclass(frozen=True)
class SupplementalFinding:
    signed_number: str
    wording: str
    results: str
    is_referral: bool
    referral_withdrawn: bool


@dataclass(frozen=True)
class SignedFindings:
    diagnosis_number: str
    diagnoses: tuple[DiagnosisFinding, ...]
    additions: tuple[SupplementalFinding, ...]
    version_ids: tuple[int, ...]
    damaged: bool = False


def peer_rows(cases):
    """Case facts for comparison. Patient identity is represented only by an internal key."""
    corrections = CaseCorrection.objects.filter(case_id=OuterRef("pk")).order_by("-sequence")
    versions = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    move = corrections.filter(kind=CorrectionKind.MOVE, merge_id__isnull=True)
    return cases.annotate(
        history_correction=Subquery(corrections.values("pk")[:1]),
        history_move=Subquery(move.values("pk")[:1]),
        history_version=Subquery(versions.values("pk")[:1]),
    ).values_list(
        "pk",
        "number",
        "patient_id",
        "received_at",
        "is_demonstration",
        "case_type__kind",
        "case_type_id",
        "revision",
        "history_correction",
        "history_move",
        "history_version",
    )


def previous_peers(reader, anchor, family):
    """Earlier readable local cases, using the same receipt and accession order as Cases. A
    clinical case has no diagnosis to compare."""
    return (
        readable_cases(reader)
        .filter(
            patient_id__in=family,
            is_demonstration=anchor.is_demonstration,
        )
        .filter(
            Q(received_at__lt=anchor.received_at)
            | Q(received_at=anchor.received_at, pk__lt=anchor.pk)
        )
        .exclude(case_type__kind=CaseKind.CLINICAL)
    )


def assigned_to(reader, case_id):
    return Assignment.objects.filter(
        case_id=case_id, pathologist_id=reader.pk, replaced_by__isnull=True
    ).exists()


def assigned_case_peer(reader, case_id, *, include_signed=False):
    if not can_take(reader):
        return None
    scope = readable_cases(reader) if include_signed else open_cases(reader)
    row = peer_rows(scope.filter(pk=case_id)).first()
    if row is not None and assigned_to(reader, case_id):
        return CasePeer(*row)
    return None


def _digest(reader, family, anchor, prior):
    state = (reader.pk, family, anchor.binding, prior.binding)
    return salted_hmac(OPEN_SALT, repr(state), algorithm="sha256").hexdigest()


def case_link(route, anchor, item, *, args):
    return reverse(
        route, args=args, query={"previous_from": anchor.pk, "previous_claim": item.claim}
    )


def reviewed_peers(reader, anchor, family, peers, *, recorded=False):
    salt = RECORDED_OPEN_SALT if recorded else OPEN_SALT
    rows = []
    for prior in peers:
        claim = signing.dumps(_digest(reader, family, anchor, prior), salt=salt)
        rows.append(PreviousCase(prior, claim, prior.version_id is not None))
    return PreviousCases(anchor, tuple(rows))


def previous_cases(reader, case_id):
    """Read the editor's earlier cases and issue evidence for each one-step open."""
    anchor = assigned_case_peer(reader, case_id)
    if anchor is None:
        return None
    family = linked_patient_ids(reader, anchor.patient_id)
    earlier = previous_peers(reader, anchor, family).order_by("-received_at", "-pk")
    return reviewed_peers(reader, anchor, family, (CasePeer(*row) for row in peer_rows(earlier)))


def _read_open_claim(claim):
    for salt in (OPEN_SALT, RECORDED_OPEN_SALT):
        try:
            digest = signing.loads(claim, salt=salt, max_age=OPEN_MAX_AGE)
        except signing.BadSignature:
            continue
        if isinstance(digest, str):
            return digest, salt == RECORDED_OPEN_SALT
    raise Http404(UNAVAILABLE)


def check_previous_open(request, reader, prior_id, *, source_id=None):
    """Check a linked open in the same database snapshot that will render its destination."""
    query = request.GET
    if "previous_from" not in query and "previous_claim" not in query:
        return
    sources = query.getlist("previous_from")
    claims = query.getlist("previous_claim")
    if len(sources) != 1 or len(claims) != 1:
        raise Http404(UNAVAILABLE)
    source, claim = sources[0], claims[0]
    if not (source.isascii() and source.isdigit() and 1 <= len(source) <= 19 and len(claim) <= 200):
        raise Http404(UNAVAILABLE)
    case_id = int(source)
    if not 1 <= case_id <= 2**63 - 1 or (source_id is not None and case_id != source_id):
        raise Http404(UNAVAILABLE)
    digest, recorded = _read_open_claim(claim)
    anchor = assigned_case_peer(reader, case_id, include_signed=recorded)
    if anchor is None:
        raise Http404(UNAVAILABLE)
    family = linked_patient_ids(reader, anchor.patient_id)
    row = peer_rows(previous_peers(reader, anchor, family).filter(pk=prior_id)).first()
    if row is None or not constant_time_compare(
        digest, _digest(reader, family, anchor, CasePeer(*row))
    ):
        raise Http404(UNAVAILABLE)


class _OnlyDiagnoses(Func):
    """Keep diagnosis wording and group letters. Never select a whole group or document."""

    output_field = JSONField()
    template = """(
        SELECT jsonb_agg(jsonb_build_array(entry.value -> 'parts', entry.value ->> 'diagnosis')
                        ORDER BY entry.ordinality)
        FROM jsonb_array_elements(%(expressions)s -> 'diagnoses')
            WITH ORDINALITY AS entry(value, ordinality)
    )"""


def _same_peer(peer):
    return Q(
        pk=peer.pk,
        patient_id=peer.patient_id,
        case_type_id=peer.case_type_id,
        case_type__kind=peer.case_kind,
        revision=peer.revision,
        history_correction=peer.correction_id,
        history_version=peer.version_id,
    )


def unchanged_peers(reader, *peers):
    """Limit the protected report statement to the linkage the editor's reading saw."""
    scoped = readable_cases(reader).order_by()
    corrections = CaseCorrection.objects.filter(case_id=OuterRef("pk")).order_by("-sequence")
    versions = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    return scoped.alias(
        history_correction=Subquery(corrections.values("pk")[:1]),
        history_version=Subquery(versions.values("pk")[:1]),
    ).filter(Q(*(_same_peer(peer) for peer in peers), _connector=Q.OR))


class _ReportChecksum(Func):
    """The database's raw-text checksum, before any JSON cast or projection."""

    output_field = CharField()
    template = "encode(sha256(convert_to(%(expressions)s, 'UTF8')), 'hex')"


def _current_editions(scoped):
    """Select the shared source and surviving additions using only immutable version links."""
    ordered = scoped.order_by("report_id", "sequence").values_list(
        "pk", "kind", "replaces_id", "replaced_by__pk", "current_source"
    )
    additions = {}
    needed = []
    for pk, kind, replaces, replacement, source in ordered:
        adds = kind == VersionKind.ADDENDUM or additions.get(replaces, False)
        additions[pk] = adds
        if pk == source or (replacement is None and adds):
            needed.append(pk)
    return needed


@sensitive_variables()
def _findings(reader, history):
    subjects = [item.case for item in history.rows if item.signed]
    allowed_cases = unchanged_peers(reader, *subjects)
    anchor = (
        unchanged_peers(reader, history.anchor)
        .filter(
            pk__in=open_cases(reader),
        )
        .filter(
            Exists(
                Assignment.objects.filter(
                    case_id=OuterRef("pk"),
                    pathologist_id=reader.pk,
                    replaced_by__isnull=True,
                )
            )
        )
    )
    current_sources = ReportVersion.objects.filter(
        report_id=OuterRef("report_id"), kind__in=(VersionKind.ORIGINAL, VersionKind.AMENDMENT)
    ).order_by("-sequence")
    scoped = (
        ReportVersion.objects.filter(report__case_id__in=allowed_cases)
        .annotate(current_source=Subquery(current_sources.values("pk")[:1]))
        .filter(Exists(anchor))
    )
    needed = _current_editions(scoped)
    if not needed:
        return {}
    editions = (
        scoped.filter(pk__in=needed)
        .annotate(
            changed_digest=_ReportChecksum(F("content")),
        )
        .annotate(
            damaged=DatabaseCase(
                When(content_sha256=F("changed_digest"), then=False),
                default=True,
            )
        )
        .alias(
            document=DatabaseCase(
                When(damaged=False, then=Cast("content", JSONField())),
                output_field=JSONField(),
            )
        )
        .annotate(
            diagnoses=DatabaseCase(
                When(pk=F("current_source"), then=_OnlyDiagnoses(F("document"))),
                output_field=JSONField(),
            ),
            wording=Coalesce(
                KeyTextTransform.from_lookup("document__amendment__referral__summary"),
                KeyTextTransform.from_lookup("document__addition__text"),
                KeyTextTransform.from_lookup("document__amendment__preserved__text"),
            ),
            results=Coalesce(
                KeyTextTransform.from_lookup("document__addition__results"),
                KeyTextTransform.from_lookup("document__amendment__preserved__results"),
            ),
            signed_number=Coalesce(
                KeyTextTransform.from_lookup("document__amendment__referral__corrected_in"),
                KeyTextTransform.from_lookup("document__amendment__preserved__version__number"),
            ),
            is_referral=DatabaseCase(
                When(
                    Q(document__addition__has_key="referral")
                    | Q(document__amendment__preserved__has_key="referral"),
                    then=True,
                ),
                default=False,
            ),
            referral_withdrawn=DatabaseCase(
                When(document__amendment__referral__withdrawn=True, then=True),
                default=False,
            ),
        )
        .order_by("report__case_id", "sequence")
        .values_list(
            "report__case_id",
            "pk",
            "number",
            "current_source",
            "damaged",
            "diagnoses",
            "wording",
            "results",
            "signed_number",
            "is_referral",
            "referral_withdrawn",
        )
    )
    findings = {}
    damaged_cases = set()
    for (
        case_id,
        pk,
        number,
        source,
        damaged,
        groups,
        wording,
        results,
        signed_number,
        is_referral,
        referral_withdrawn,
    ) in editions:
        if damaged:
            damaged_cases.add(case_id)
            continue
        item = findings.get(case_id, SignedFindings("", (), (), ()))
        if pk == source:
            item = replace(
                item,
                diagnosis_number=number,
                diagnoses=tuple(
                    DiagnosisFinding(tuple(parts), wording) for parts, wording in groups or ()
                ),
            )
        if wording:
            item = replace(
                item,
                additions=(
                    *item.additions,
                    SupplementalFinding(
                        signed_number or number,
                        wording,
                        results or "",
                        is_referral,
                        referral_withdrawn,
                    ),
                ),
            )
        findings[case_id] = replace(item, version_ids=(*item.version_ids, pk))
    for case_id in damaged_cases:
        findings[case_id] = SignedFindings("", (), (), (), damaged=True)
    return findings


@sensitive_variables()
def signed_findings(request, reader, history):
    """Show current shared findings and surviving additions after a held report-read decision.

    The editor itself has already completed its snapshot. The protected statement must still
    see its cases, patient keys, corrections and signed versions as that snapshot saw them.
    """
    if not any(item.signed for item in history.rows):
        return {}, "none"
    if not may_read_content(reader):
        return {}, "restricted"
    with transaction.atomic(), holding(reader) as current:
        if current is None or not (may_view(current) and can_take(current)):
            return {}, "restricted"
        if not assigned_to(current, history.anchor.pk):
            return {}, "restricted"
        if not reveal_confirmation.may_reveal(request):
            return {}, "confirm"
        return _findings(current, history), "shown"


def note_previous_cases(request, history, findings):
    for item in history.rows:
        peer = item.case
        access.note(request, AccessKind.RECORD, target=Case(pk=peer.pk), patient_id=peer.patient_id)
        if issued := findings.get(peer.pk):
            for pk in issued.version_ids:
                access.note(
                    request,
                    AccessKind.RECORD,
                    target=ReportVersion(pk=pk),
                    patient_id=peer.patient_id,
                )
