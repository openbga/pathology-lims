"""Reasoned corrections to issued versions of a signed-out case.

One draft belongs to its opener and the exact version they chose. Its revisions
are append-only. A replacement ends all work on that target. A correction to
another target leaves the draft in place but changes the shared source. The
author must reapply their changes against that version before they can sign.

Ordinary reads use one snapshot. To return identifying values, hold the acting
account, check its explicit grant and apply the laboratory's reveal setting.
Views note the reads with the answer. Writes take the same locks as sign-out,
with the category before the case and the draft after the report. For a signature,
confirmation commits separately before the transaction that issues the version.
"""

import hmac
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from accounts.acting import holding
from accounts.models import User
from accounts.roles import (
    PATIENT_CAPABILITY,
    SUPERVISE_CYTOLOGY_CAPABILITY,
    has_capability,
    require_capability,
)
from cases.models import Case
from cases.selectors import readable_cases
from cases.services import LockedCase, lock_case_parts
from cases.status import with_status
from core import reveal_confirmation, signoffs
from core.audit import record_event
from core.concurrency import at_read_committed, one_reading
from core.models import SignOffMeaning
from core.patient_information import may_view
from intraoperative import reporting as operative
from jobs.locks import share_lock

from . import (
    amendment_fields,
    clinical_fields,
    copies,
    intraoperative_fields,
    marker_fields,
    referrals,
    remote_sites,
    services,
)
from . import content as document
from .models import (
    AMENDMENT_REASON_MAX,
    AmendmentCategory,
    AmendmentDraft,
    AmendmentRevision,
    Report,
    ReportVersion,
)
from .rules import NO_PASSWORD, checked_text
from .stage import SIGNED_OUT

OPENED = "report.amendment_opened"
SAVED = "report.amendment_saved"
CHANGED = "The report, draft or recipients changed. Review your changes again."
CATEGORY_CHANGED = "Choose an active amendment category and check its current wording."
NOT_ALLOWED = "Amending a report needs the Pathologist role and Can sign out cases."
REQUIRED = {
    "password": "Enter your password to sign the amendment.",
    "otp": "Enter a code from your authenticator app or a recovery code to sign the amendment.",
}


class RevealRequired(PermissionDenied):
    """The page must ask for the laboratory's first-reveal confirmation."""


@dataclass(frozen=True, repr=False)
class _State:
    current: User
    case: Case | LockedCase
    report: Report
    versions: services._FrozenVersions
    draft: AmendmentDraft | None
    head: AmendmentRevision | None
    send_out: referrals.Review
    choice_time: datetime | None = None

    def conversations(self):
        if "intraoperative" in self.versions.source_content:
            return intraoperative_fields.conversations(self.case.pk)
        return {}


@dataclass(frozen=True, repr=False)
class _Saved:
    draft_id: int
    revision: int
    target_id: int
    target_number: str
    source_id: int
    source_number: str
    category_id: int
    category_revision: int
    category_code: str
    category_name: str
    reason: str
    has_identity: bool
    correct_call_log: bool
    changes: tuple[str, ...]
    values: dict[str, str]


@dataclass(frozen=True, repr=False)
class Editor(_Saved):
    saved_source_number: str
    source_changed: bool
    category_changed: bool
    fields: tuple[amendment_fields.Field, ...]
    referral: referrals.Choice | None
    referral_required: bool
    referral_selected: bool
    referral_changed: bool
    gynecologic: bool
    corrections: tuple[clinical_fields.Correction, ...]

    @property
    def unavailable_findings(self):
        return tuple(field.label for field in self.fields if field.unavailable(self.values))


@dataclass(frozen=True, repr=False)
class Preview(_Saved):
    number: str
    signer: str
    meaning: str
    destinations: tuple[copies.Selection, ...]
    asks_code: bool
    ordering_organization: str
    ordering_site: str | None
    target_has_call_log: bool
    call_log: dict | None
    seen: str
    referral: referrals.Choice | None
    # Read with the evidence, so the page names every one that `seen` covers.
    corrections: tuple[clinical_fields.Correction, ...]


def can_amend(user):
    """Assignment governs only the original signature."""
    return services.can_add_addendum(user)


def _changed():
    return ValidationError(CHANGED, code="changed")


def _actor(actor):
    if not isinstance(actor, User) or type(actor.pk) is not int:
        raise PermissionDenied(NOT_ALLOWED)


def _require_author(current):
    if current is None or not can_amend(current):
        raise PermissionDenied(NOT_ALLOWED)


@sensitive_variables()
def _require_findings(current, values):
    selected = amendment_fields.findings(values)
    if selected:
        require_capability(current, SUPERVISE_CYTOLOGY_CAPABILITY)
    return selected


def _require_identity(current):
    require_capability(current, PATIENT_CAPABILITY)
    request = services._signer(current)
    if not reveal_confirmation.may_reveal(request):
        raise RevealRequired


def _ids(case_id, target_id):
    return services._pk(case_id, Case, "case"), services._pk(target_id, ReportVersion, "target")


def _check_revision(revision):
    if type(revision) is not int or not 1 <= revision <= 2**31 - 1:
        raise _changed()


def _selection(category_id, category_revision):
    _check_revision(category_revision)
    category = AmendmentCategory.objects.filter(
        pk=category_id, revision=category_revision, is_active=True
    ).first()
    if category is None:
        raise ValidationError({"category": CATEGORY_CHANGED})
    return category


def _draft(current, report, target_id, *, lock=False):
    drafts = AmendmentDraft.objects.filter(
        opened_by=current, target_id=target_id, target__report=report
    )
    if lock:
        drafts = drafts.select_for_update(of=("self",))
    return drafts.first()


def _head(draft, expected_revision):
    if draft is None:
        raise PermissionDenied("Only the pathologist who opened this amendment can work on it.")
    head = (
        draft.revisions.select_related("category", "source")
        .defer("source__content")
        .order_by("-revision")
        .first()
    )
    if head is None or (expected_revision is not None and head.revision != expected_revision):
        raise _changed()
    return head


@contextmanager
@sensitive_variables()
def _locked(
    actor,
    case_id,
    target_id,
    *,
    expected_revision=None,
    category_id=None,
    opening=False,
    identity=False,
    verified=None,
    values=None,
):
    """Also used for a protected read, outside the page's repeatable-read snapshot."""
    _actor(actor)
    if not at_read_committed():
        raise ValidationError(services.ISOLATION)
    conversations = intraoperative_fields.selected(values or {})
    if conversations:
        _require_author(User.objects.filter(pk=actor.pk).first())
    account = services._held_signer(actor, verified) if verified else holding(actor)
    with (
        intraoperative_fields.hold_parties(actor, case_id, conversations) as parties,
        account as current,
    ):
        _require_author(current)
        if identity:
            _require_identity(current)
        selected = _require_findings(current, values or {})
        choice_time = amendment_fields.hold_findings(selected) if selected else None
        held = (
            document.hold_sources(case_id, conversations=parties)
            if parties
            else document.hold_sources(case_id)
        )
        if held is None:
            raise _changed()
        if category_id is None:
            # Only a lock hint. Reject a changed head below, after the case and draft locks.
            category_id = (
                AmendmentRevision.objects.filter(
                    draft__opened_by=current,
                    draft__target_id=target_id,
                    draft__target__report__case_id=case_id,
                    draft__target__report__case_id__in=readable_cases(current),
                )
                .order_by("-revision")
                .values_list("category_id", flat=True)
                .first()
            )
        if values:
            marker_fields.hold_choices(values)
        share_lock(AmendmentCategory, [category_id])
        case, _ = lock_case_parts(actor=current, case_id=case_id, open_only=False, clinical=True)
        send_out = (
            referrals.Review()
            if opening
            else referrals.amendment_review(current, case.pk, target_id, lock=True)
        )
        report = (
            Report.objects.select_for_update()
            .filter(case_id=case.pk, case_id__in=readable_cases(current))
            .first()
        )
        if case.status != SIGNED_OUT or report is None:
            raise _changed()
        draft = _draft(current, report, target_id, lock=True)
        _require_author(current)
        if selected:
            require_capability(current, SUPERVISE_CYTOLOGY_CAPABILITY)
        if not held.same_case_rows(document.sources_of(case.pk)):
            raise _changed()
        head = None if opening else _head(draft, expected_revision)
        if head is not None:
            if (verified or identity) and category_id != head.category_id:
                raise _changed()
            if head.has_identity and not identity:
                _require_identity(current)
            if head.referral_source_id:
                require_capability(current, PATIENT_CAPABILITY)
            if verified or values is not None:
                saved_findings = _require_findings(current, head.amendment_values)
                if verified and (
                    saved_findings != selected
                    or intraoperative_fields.selected(head.amendment_values) != conversations
                ):
                    raise _changed()
        versions = services._frozen_versions(report, target_id, changed=_changed)
        yield _State(current, case, report, versions, draft, head, send_out, choice_time)


@contextmanager
@sensitive_variables()
def _reading(actor, case_id, target_id, *, expected_revision=None, identity=False):
    _actor(actor)
    if not identity:
        with one_reading():
            current = User.objects.filter(pk=actor.pk).first()
            _require_author(current)
            case = (
                with_status(Case.objects.filter(pk=case_id, pk__in=readable_cases(current)))
                .only("pk", "revision")
                .first()
            )
            if case is None or case.status != SIGNED_OUT:
                raise _changed()
            report = Report.objects.get(case_id=case_id)
            draft = _draft(current, report, target_id)
            head = _head(draft, expected_revision)
            if not head.has_identity:
                if head.referral_source_id:
                    require_capability(current, PATIENT_CAPABILITY)
                versions = services._frozen_versions(report, target_id, changed=_changed)
                send_out = referrals.amendment_review(current, case.pk, target_id)
                yield _State(current, case, report, versions, draft, head, send_out)
                return
            expected_revision = head.revision
    # Re-read under the access gate before returning even the author's own identity entries.
    with (
        transaction.atomic(),
        _locked(
            actor, case_id, target_id, expected_revision=expected_revision, identity=True
        ) as state,
    ):
        yield state


@sensitive_variables()
def _append(
    state, category, reason, *, values, changes, collection=None, calls=None, referral=None
):
    head = state.head
    saved_at = services._database_clock()
    choice_time = state.choice_time or clinical_fields.reviewed_at(values)
    if choice_time and saved_at < choice_time:
        raise ValidationError(
            "The clock precedes the selected result. Try again later.", code="clock"
        )
    if head is not None and saved_at < head.saved_at:
        raise ValidationError("The clock precedes the last save. Try again later.", code="clock")
    if calls and calls.recorded_at and saved_at < calls.recorded_at:
        raise ValidationError(
            "The clock precedes the latest call log entry. Try again later.", code="clock"
        )
    if referral and saved_at < referral.recorded_at:
        raise ValidationError(
            "The clock precedes the latest send-out change. Try again later.", code="clock"
        )
    with services._checked(("reports_amendment_has_revision",)):
        draft = state.draft or AmendmentDraft.objects.create(
            target_id=state.versions.target.pk, opened_by_id=state.current.pk, opened_at=saved_at
        )
        revision = AmendmentRevision.objects.create(
            draft=draft,
            revision=head.revision + 1 if head else 1,
            saved_by_id=state.current.pk,
            saved_at=saved_at,
            source_id=state.versions.source.pk,
            category=category,
            category_code=category.code,
            category_name=category.name,
            category_revision=category.revision,
            reason=reason,
            amendment_values=values,
            changes=changes,
            has_identity=bool(values.keys() & amendment_fields.IDENTITY_KEYS),
            collection_zone=collection.tzinfo.key if collection else None,
            collection_instant=collection,
            **(referral.fields(correction=True) if referral else {}),
        )
        record_event(
            actor=state.current,
            action=SAVED if head else OPENED,
            obj=state.versions.target,
            after={
                "draft": draft.pk,
                "amendment_revision": revision.pk,
                "revision": revision.revision,
                "source": revision.source_id,
                "category": category.pk,
                "category_revision": category.revision,
                "saved_at": document.iso_instant(saved_at),
                **({"referral_source": referral.pk} if referral else {}),
            },
        )
    return revision


@sensitive_variables()
@transaction.atomic
def open_amendment(*, actor, case_id, target_id, category_id, category_revision, reason):
    """A duplicate opening resumes the same draft without overwriting its reason or changes."""
    case_id, target_id = _ids(case_id, target_id)
    category_id = services._pk(category_id, AmendmentCategory, "category")
    with _locked(actor, case_id, target_id, category_id=category_id, opening=True) as state:
        if state.draft is not None:
            return state.draft
        # The case lock serializes receipt, withdrawal and dispatch changes. Either the
        # grant or the original can change after the page displayed the opening form.
        if (
            not may_view(state.current)
            and referrals.amendment_review(
                state.current, case_id, target_id, offer_choice=False
            ).required
        ):
            require_capability(state.current, PATIENT_CAPABILITY)
        category = _selection(category_id, category_revision)
        reason = checked_text(reason, "reason", AMENDMENT_REASON_MAX)
        return _append(state, category, reason, values={}, changes=[]).draft


@sensitive_variables()
def _saved(state):
    """No original narrative, identifier, checksum or password leaves this service."""
    versions, head = state.versions, state.head
    values = head.amendment_values
    _require_findings(state.current, values)
    if bool(values.keys() & amendment_fields.IDENTITY_KEYS) != head.has_identity:
        raise ValidationError(services.DAMAGED_TARGET, code="damaged")
    return {
        "draft_id": head.draft_id,
        "revision": head.revision,
        "target_id": versions.target.pk,
        "target_number": versions.target.number,
        "source_id": versions.source.pk,
        "source_number": versions.source.number,
        "category_id": head.category_id,
        "category_revision": head.category_revision,
        "category_code": head.category_code,
        "category_name": head.category_name,
        "reason": head.reason,
        "has_identity": head.has_identity,
        "correct_call_log": head.correct_call_log,
        "changes": tuple(head.changes),
        "values": values,
    }


def _category_changed(head):
    return not head.category.is_active or head.category.revision != head.category_revision


@sensitive_variables()
def amendment_editor(actor, case_id, target_id, *, identity=False):
    """Available selectors and the opener's own saved input, including stale work."""
    case_id, target_id = _ids(case_id, target_id)
    if type(identity) is not bool:
        raise _changed()
    with _reading(actor, case_id, target_id, identity=identity) as state:
        head = state.head
        choice = state.send_out.choice
        selected = bool(choice and choice.matches(head))
        gynecologic = "gynecology" in state.versions.source_content
        corrections = clinical_fields.corrections(state.versions.source_content)
        return Editor(
            **_saved(state),
            saved_source_number=head.source.number,
            source_changed=head.source_id != state.versions.source.pk,
            category_changed=_category_changed(head),
            referral=choice,
            referral_required=state.send_out.required,
            referral_selected=selected,
            referral_changed=bool(head.referral_source_id and not selected),
            gynecologic=gynecologic,
            corrections=corrections,
            fields=amendment_fields.fields(
                state.versions.source_content,
                identity=identity or head.has_identity,
                target=state.versions.target_content,
                saved=head.amendment_values,
                referral=bool(choice or head.referral_source_id),
                calls=state.conversations(),
                supervise=gynecologic
                and has_capability(state.current, SUPERVISE_CYTOLOGY_CAPABILITY),
                corrections=corrections,
            ),
        )


@sensitive_variables()
def _conversations(section):
    """A different placement or an offset showing the same instant is not a correction."""
    if not section:
        return []
    return [
        {**entry, "occurred_at": datetime.fromisoformat(entry["occurred_at"])}
        for entry in section["entries"]
    ]


@sensitive_variables()
def _require_different_calls(versions, calls, *, signing=False):
    if _conversations(versions.target_content.get("call_log")) == _conversations(calls.section):
        if signing:
            raise _changed()
        raise ValidationError(
            "The printed conversations have not changed. Check the case call log and "
            "the laboratory's print setting before correcting this report.",
            code="no_changes",
        )


@sensitive_variables()
@transaction.atomic
def save_amendment(
    *,
    actor,
    case_id,
    target_id,
    expected_revision,
    source_id,
    category_id,
    category_revision,
    reason,
    values,
    correct_call_log=False,
    referral_token="",
):
    """Save the whole proposed correction against the specific shared fields reviewed."""
    case_id, target_id = _ids(case_id, target_id)
    source_id = services._pk(source_id, ReportVersion, "source")
    category_id = services._pk(category_id, AmendmentCategory, "category")
    _check_revision(expected_revision)
    if type(correct_call_log) is not bool:
        raise ValidationError({"correct_call_log": amendment_fields.BAD_SELECTION})
    values = amendment_fields.submitted(values)
    with _locked(
        actor,
        case_id,
        target_id,
        expected_revision=expected_revision,
        category_id=category_id,
        values=values,
    ) as state:
        if source_id != state.versions.source.pk:
            raise _changed()
        head = state.head
        if not head.has_identity and values.keys() & amendment_fields.IDENTITY_KEYS:
            _require_identity(state.current)
        referral = state.send_out.select(state.current, values, referral_token)
        category = _selection(category_id, category_revision)
        reason = checked_text(reason, "reason", AMENDMENT_REASON_MAX)
        calls = services._review_calls(case_id) if correct_call_log else None
        if calls is not None:
            _require_different_calls(state.versions, calls)
        proposed, changes, collection = amendment_fields.revision_values(
            state.versions.source_content,
            values,
            target=state.versions.target_content,
            saved=head.amendment_values,
            correct_call_log=correct_call_log,
            referral=referral,
            referral_required=state.send_out.required,
            calls=state.conversations(),
        )
        if (
            head.source_id == source_id
            and head.category_id == category_id
            and head.category_revision == category_revision
            and head.reason == reason
            and head.amendment_values == proposed
            and head.correct_call_log == correct_call_log
            and (referral.matches(head) if referral else head.referral_source_id is None)
        ):
            raise ValidationError("These changes are already saved.", code="no_changes")
        return _append(
            state,
            category,
            reason,
            values=proposed,
            changes=changes,
            collection=collection,
            calls=calls,
            referral=referral,
        )


@sensitive_variables()
def _proposal(state, *, verified=None):
    current, versions, head = state.current, state.versions, state.head
    if head.source_id != versions.source.pk or _category_changed(head):
        raise _changed()
    referral = state.send_out.saved(head)
    saved = _saved(state)
    calls = services._review_calls(state.case.pk)
    if head.correct_call_log:
        _require_different_calls(versions, calls, signing=verified is not None)
    corrected, values, changes = amendment_fields.correction(
        versions.source_content,
        saved["values"],
        revision=head,
        target=versions.target_content,
        referral=referral,
        referral_required=state.send_out.required,
        calls=state.conversations(),
    )
    if values != saved["values"] or changes != head.changes:
        raise ValidationError(services.DAMAGED_TARGET, code="damaged")
    body = document.amendment(
        versions.target_content,
        source=versions.source_content,
        sequence=versions.latest["sequence"] + 1,
        corrected=corrected,
        category={
            "id": head.category_id,
            "revision": head.category_revision,
            "code": head.category_code,
            "name": head.category_name,
        },
        reason=head.reason,
        changes=changes,
        call_log=calls.section,
    )
    signer = signoffs.name_of(current)
    destinations = copies.for_addendum(state.report.pk)
    factors = services._check_factors(current, verified) if verified else confirmation.read(current)
    if not factors.password:
        raise ValidationError(NO_PASSWORD, code="no_password")
    evidence = {
        "actor": current.pk,
        "signer": document.signer_claim(current.pk, signer),
        "meaning": SignOffMeaning.AMENDMENT_SIGNED,
        "factors": [factors.password_hash, sorted(factors.apps), sorted(factors.authenticators)],
        "case": state.case.pk,
        "revision": state.case.revision,
        "report": state.report.pk,
        "target": versions.target.pk,
        "source": versions.source.pk,
        "latest": versions.latest,
        "call_log": calls.evidence,
        "draft": head.draft_id,
        "head": [head.pk, head.revision],
        "content": document.seen_claim(body),
        "copies": document.sources_claim({"copies": copies.revisions(state.case.pk)}, destinations),
        **({"referral": referral.token} if referral else {}),
    }
    corrections = clinical_fields.corrections(versions.source_content)
    if corrections:
        # The review names the ones it leaves out, so one made or reviewed since needs another look.
        evidence["results"] = [[row.key, row.result and row.result.pk] for row in corrections]
    seen = salted_hmac("reports.amendment.seen", document.canonical(evidence), algorithm="sha256")
    preview = Preview(
        **saved,
        number=body["version"]["number"],
        signer=signer,
        meaning=SignOffMeaning.AMENDMENT_SIGNED.label,
        destinations=destinations,
        asks_code=factors.app,
        ordering_organization=body["client"]["name"],
        ordering_site=body["client"]["site"],
        target_has_call_log=bool(versions.target_content.get("call_log")),
        call_log=document.display_call_log(calls.section),
        referral=referral,
        corrections=corrections,
        seen=seen.hexdigest(),
    )
    return preview, body, calls.recorded_at


@sensitive_variables()
def preview_amendment(actor, case_id, target_id, *, expected_revision):
    """Review a stored proposal. A fresh source or category needs an explicit new save."""
    case_id, target_id = _ids(case_id, target_id)
    _check_revision(expected_revision)
    with _reading(actor, case_id, target_id, expected_revision=expected_revision) as state:
        preview, _, _ = _proposal(state)
        return preview


@one_reading()
@sensitive_variables()
def _signing_choices(actor, case_id, target_id, expected_revision):
    """Authorize the saved selection before factors. It is only a lock hint until reread."""
    current = User.objects.filter(pk=actor.pk).first()
    _require_author(current)
    proposal = (
        AmendmentRevision.objects.filter(
            Q(draft__target__report__case__gynecology_workflow__isnull=False)
            | operative.has_history("draft__target__report__case_id"),
            draft__opened_by=current,
            draft__target_id=target_id,
            draft__target__report__case_id=case_id,
            draft__target__report__case_id__in=readable_cases(current),
            revision=expected_revision,
        )
        .only("has_identity", "referral_source_id")
        .first()
    )
    if proposal is None:
        return {}
    if proposal.has_identity:
        _require_identity(current)
    if proposal.referral_source_id:
        require_capability(current, PATIENT_CAPABILITY)
    return _require_findings(current, proposal.amendment_values) | intraoperative_fields.selected(
        proposal.amendment_values
    )


@sensitive_variables()
def sign_amendment(
    *,
    actor,
    case_id,
    target_id,
    expected_revision,
    password,
    otp=None,
    seen,
    remote_site=None,
):
    """Release only the exact reviewed revision, using the current signer's own request."""
    request = services._signer(actor)
    case_id, target_id = _ids(case_id, target_id)
    _check_revision(expected_revision)
    if not isinstance(seen, str) or len(seen) != 64 or not seen.isascii():
        raise _changed()
    password = services._typed("password", password, required=True, messages=REQUIRED)
    otp = services._typed("otp", otp, required=False, messages=REQUIRED)
    selected = _signing_choices(actor, case_id, target_id, expected_revision)
    remote_site_id = remote_sites.chosen(remote_site)
    verified = services._confirm_signer(request, actor.pk, password, otp, messages=REQUIRED)
    with (
        transaction.atomic(durable=True),
        _locked(
            actor,
            case_id,
            target_id,
            expected_revision=expected_revision,
            verified=verified,
            values=selected,
        ) as state,
    ):
        preview, body, call_recorded_at = _proposal(state, verified=verified)
        if not hmac.compare_digest(seen, preview.seen):
            raise _changed()
        return services._write(
            state.current,
            case_id,
            body,
            preview.signer,
            preview.destinations,
            call_recorded_at=call_recorded_at,
            report=state.report,
            replaces_id=target_id,
            amendment_revision=state.head,
            remote_site_id=remote_site_id,
        )
