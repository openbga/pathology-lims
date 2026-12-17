"""A local summary belongs to one send-out and its own chain of signed replacements.

Only the first addendum claims the original. A correction selects the exact
current evidence again. An amendment to other details carries the attribution
already on its target. History links need no report text, PDF or patient data.
"""

import hmac
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, Max, OuterRef, Subquery
from django.db.models.functions import Coalesce, Greatest
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.models import User
from accounts.roles import PATIENT_CAPABILITY, require_capability
from cases.selectors import case_records, readable_cases
from core.concurrency import one_reading
from core.patient_information import may_view
from custody.material import valid_id
from referrals import source_selectors
from referrals.models import Dispatch, DispatchRevision, Source, dispatch_number

from .content import canonical
from .models import ReportVersion

SUMMARY = "referral_summary"
CHANGED = "The send-out or original changed. Check the current details before signing."


@dataclass(frozen=True)
class _Reference:
    source_id: int
    revision_id: int
    withdrawal_id: int | None


@dataclass(frozen=True, repr=False)
class Choice:
    """A reviewed original, or the decision to withdraw it. No protected file details."""

    pk: int
    sequence: int
    dispatch_id: int
    dispatch_number: str
    test: str
    locations: tuple[source_selectors.Place, ...]
    attachment_id: int | None
    current_target_id: int
    current_target_number: str
    token: str
    recorded_at: datetime
    _reference: _Reference

    @property
    def withdrawn(self):
        return self._reference.withdrawal_id is not None

    @property
    def projection(self):
        return {
            "test": self.test,
            "locations": [{"name": p.name, "address": p.address} for p in self.locations],
        }

    def fields(self, *, correction=False):
        fields = {
            "referral_source_id": self.pk,
            "referral_dispatch_revision_id": self._reference.revision_id,
        }
        if correction:
            fields["referral_withdrawal_id"] = self._reference.withdrawal_id
        return fields

    def matches(self, head):
        return self._reference == _Reference(
            head.referral_source_id, head.referral_dispatch_revision_id, head.referral_withdrawal_id
        )


@dataclass(frozen=True)
class Status:
    source_id: int | None
    signed: bool
    issued: dict[int, str]
    current_number: str | None
    review_required: bool
    can_amend: bool
    addendum: Choice | None


@dataclass(frozen=True)
class Link:
    dispatch_id: int
    dispatch_number: str
    source_id: int
    sequence: int
    review_required: bool
    can_amend: bool


@dataclass(frozen=True)
class _Issued:
    number: str
    reference: _Reference
    dispatch_id: int
    test: str


def _issues(versions):
    """In report sequence, inherit only from what was replaced, never from shared findings."""
    rows = versions.order_by("report_id", "sequence").values_list(
        "pk",
        "number",
        "replaces_id",
        Coalesce("referral_source_id", "amendment_revision__referral_source_id"),
        Coalesce(
            "referral_dispatch_revision_id", "amendment_revision__referral_dispatch_revision_id"
        ),
        "amendment_revision__referral_withdrawal_id",
        Coalesce(
            "referral_source__dispatch_id", "amendment_revision__referral_source__dispatch_id"
        ),
        Coalesce(
            "referral_dispatch_revision__test",
            "amendment_revision__referral_dispatch_revision__test",
        ),
    )
    issues = {}
    for pk, number, parent, source, revision, withdrawal, dispatch_id, test in rows:
        if source:
            issues[pk] = _Issued(
                number, _Reference(source, revision, withdrawal), dispatch_id, test
            )
        elif parent in issues:
            earlier = issues[parent]
            issues[pk] = _Issued(number, earlier.reference, earlier.dispatch_id, earlier.test)
    return issues


@dataclass(frozen=True)
class _Current:
    source_id: int
    withdrawal_id: int | None
    test: str

    def changed(self, issue):
        # A tracking or carrier correction alone does not change what was printed.
        return (
            issue.reference.source_id != self.source_id
            or issue.reference.withdrawal_id != self.withdrawal_id
            or issue.test != self.test
        )


def _current_sources(dispatch_ids):
    test = DispatchRevision.objects.filter(dispatch_id=OuterRef("dispatch_id")).order_by(
        "-sequence"
    )
    rows = (
        Source.objects.filter(dispatch_id__in=dispatch_ids)
        .annotate(current_test=Subquery(test.values("test")[:1]))
        .order_by("dispatch_id", "-sequence")
        .distinct("dispatch_id")
        .values_list("dispatch_id", "pk", "withdrawal__pk", "current_test")
    )
    return {dispatch_id: _Current(*facts) for dispatch_id, *facts in rows}


def _current(dispatch_id):
    return _current_sources([dispatch_id]).get(dispatch_id)


def requiring_review(targets):
    """Which scoped draft targets require a source review, without a protected document read."""
    sent_out = ReportVersion.objects.filter(
        report_id=OuterRef("report_id"), referral_source_id__isnull=False
    )
    versions = ReportVersion.objects.filter(
        report_id__in=targets.order_by().values("report_id")
    ).filter(Exists(sent_out))
    issues = _issues(versions)
    affected = {pk: issues[pk] for pk in targets.filter(pk__in=issues).values_list("pk", flat=True)}
    current = _current_sources({issue.dispatch_id for issue in affected.values()})
    return {pk for pk, issue in affected.items() if current[issue.dispatch_id].changed(issue)}


def _qualified(user):
    from .services import can_add_addendum

    return can_add_addendum(user) and may_view(user)


def _reader(user):
    """Check staff scope and signing eligibility on this reading's account."""
    if not valid_id(getattr(user, "pk", None)):
        raise PermissionDenied
    try:
        return User.objects.only("is_active", "client_id").get(pk=user.pk)
    except User.DoesNotExist:
        raise PermissionDenied from None


@one_reading()
def status(user, case_id, dispatch_id):
    """Staff dispatch history, including the first issue of each successive original."""
    user = _reader(user)
    if not valid_id(case_id) or not valid_id(dispatch_id):
        raise Dispatch.DoesNotExist
    dispatch = Dispatch.objects.filter(case_id__in=case_records(user), case_id=case_id).get(
        pk=dispatch_id
    )
    versions = ReportVersion.objects.filter(report__case_id=case_id)
    signed = versions.exists()
    latest = _current(dispatch.pk)
    issued = {}
    current = choice = None
    required = allowed = False
    if signed and latest:
        for issue in _issues(versions).values():
            if issue.dispatch_id == dispatch.pk:
                issued.setdefault(issue.reference.source_id, issue.number)
                current = issue
        if current:
            required = latest.changed(current)
            allowed = _qualified(user)
        elif latest.withdrawal_id is None and _qualified(user):
            choice = for_addendum(user, case_id, latest.source_id)
    return Status(
        latest.source_id if latest else None,
        signed,
        issued,
        current.number if current else None,
        required,
        allowed,
        choice,
    )


@one_reading()
def version_link(user, case_id, version_id):
    """The private staff link for this exact signed version, even after replacement."""
    user = _reader(user)
    if not valid_id(case_id) or not valid_id(version_id):
        return None
    case_number = case_records(user).filter(pk=case_id).values_list("number", flat=True).first()
    if not case_number:
        return None
    issue = _issues(ReportVersion.objects.filter(report__case_id=case_id)).get(version_id)
    if not issue:
        return None
    source = (
        Source.objects.filter(dispatch__case_id=case_id)
        .values_list("dispatch_id", "dispatch__sequence", "sequence", named=True)
        .get(pk=issue.reference.source_id)
    )
    current = not ReportVersion.objects.filter(replaces_id=version_id).exists()
    return Link(
        source.dispatch_id,
        dispatch_number(case_number, source.dispatch__sequence),
        issue.reference.source_id,
        source.sequence,
        current and _current(source.dispatch_id).changed(issue),
        current and _qualified(user),
    )


@sensitive_variables()
def _choice(user, evidence, target_id, number, withdrawal_id=None):
    """Bind the source selector's evidence to one author and the exact reviewed target."""
    reference = _Reference(evidence.pk, evidence.dispatch_revision_id, withdrawal_id)
    token = salted_hmac(
        "reports.referral",
        canonical([user.pk, target_id, evidence.pk, withdrawal_id, evidence.binding]),
        algorithm="sha256",
    )
    latest = Source.objects.filter(pk=evidence.pk).aggregate(
        at=Greatest(
            Max("recorded_at"),
            Max("reviews__recorded_at"),
            Max("withdrawal__recorded_at"),
            Max("dispatch__revisions__recorded_at"),
        )
    )["at"]
    return Choice(
        evidence.pk,
        evidence.sequence,
        evidence.dispatch_id,
        evidence.dispatch_number,
        evidence.test,
        evidence.locations,
        evidence.attachment_id,
        target_id,
        number,
        token.hexdigest(),
        latest,
        reference,
    )


@one_reading()
def for_addendum(user, case_id, referral_source_id, *, lock=False):
    """A signed receipt names its target. A pre-signature receipt starts at R1."""
    evidence = source_selectors.for_release(user, case_id, referral_source_id, lock=lock)
    if evidence is None:
        return None
    versions = ReportVersion.objects.filter(report__case_id=case_id)
    if versions.filter(referral_source__dispatch_id=evidence.dispatch_id).exists():
        return None
    target = evidence.target_id
    current_number = None
    for pk, number, replaces in versions.order_by("sequence").values_list(
        "pk", "number", "replaces_id"
    ):
        if target is None or pk == target or replaces == target:
            target, current_number = pk, number
    if current_number is None:
        return None
    return _choice(user, evidence, target, current_number)


@dataclass(frozen=True)
class Review:
    """Whether this target needs a replacement summary, and what can be selected now."""

    required: bool = False
    choice: Choice | None = None

    def select(self, user, values, token):
        if token == "" and SUMMARY not in values and not self.required:
            return None
        require_capability(user, PATIENT_CAPABILITY)
        if not (
            self.choice
            and isinstance(token, str)
            and token.isascii()
            and hmac.compare_digest(self.choice.token, token)
        ):
            raise ValidationError(CHANGED, code="changed")
        if SUMMARY not in values:
            raise ValidationError({SUMMARY: "Enter the local summary for this original."})
        return self.choice

    def saved(self, head):
        if head.referral_source_id:
            if self.choice and self.choice.matches(head):
                return self.choice
        elif not self.required:
            return None
        raise ValidationError(CHANGED, code="changed")


def amendment_review(user, case_id, target_id, *, lock=False, offer_choice=True):
    """After the ordinary amendment gate. Lock the source before the report and draft."""
    versions = ReportVersion.objects.filter(
        report__case_id=case_id, report__case_id__in=readable_cases(user)
    )
    issue = _issues(versions).get(target_id)
    if not issue:
        return Review()
    latest = _current(issue.dispatch_id)
    required = latest.changed(issue)
    if not offer_choice or not may_view(user):
        return Review(required)
    read = source_selectors.for_withdrawal if latest.withdrawal_id else source_selectors.for_release
    evidence = read(user, case_id, latest.source_id, lock=lock)
    if evidence is None:
        return Review(required)
    return Review(required, _choice(user, evidence, target_id, issue.number, latest.withdrawal_id))
