"""Review and hold a gynecologic original. Issuance stays in reports.services.

Read the route from the current screening, never from the form. An unassigned
supervisor and a reader of screening history cannot open a signing preview.
"""

from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import F, Func
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from accounts.models import User
from accounts.roles import SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY, has_capability
from cases.models import Case
from cases.selectors import readable_cases
from catalog.gynecology import authority_for, hold_choices
from catalog.models import GynecologyChoiceRevision
from core.concurrency import one_reading
from core.models import Lab
from core.signoffs import name_of
from cytology.models import GynecologyScreen, RescreenDecision, RescreenResult
from cytology.permissions import require_reviewer
from cytology.primary import PrimaryState, primary_state
from cytology.rescreen import RescreenState, rescreen_state
from further_work.status import outstanding
from histology.checking import handoffs
from histology.models import Slide
from jobs.locks import share_lock
from requisitions.status import issue_sequence
from signout import marker_projection
from signout.models import Assignment
from signout.permissions import is_pathologist, own_roles

from . import call_selectors, copies, gynecology
from . import content as document
from .models import GynecologyRelease
from .rules import NO_ADDRESS, NO_LABORATORY, NO_PASSWORD, laboratory_address
from .seen import Seen

NEEDS_SCREEN = "Review the current screening and any outstanding work before signing."
OPEN_ORDER = "Complete or cancel each open order before signing."
NOT_AUTHORIZED = "You cannot sign this screening. Check its current release route and assignment."


@dataclass(frozen=True, repr=False)
class ReleaseState:
    primary: PrimaryState
    rescreen: RescreenState


@dataclass(frozen=True, repr=False)
class Reading:
    user: User
    case: Case
    assignment: Assignment | None
    state: ReleaseState


@dataclass(frozen=True, repr=False)
class Review:
    body: dict | None
    claim: Seen | None
    destinations: tuple[copies.Selection, ...]
    problems: tuple[ValidationError, ...]
    asks_code: bool
    call_recorded_at: datetime | None = None
    marker_recorded_at: datetime | None = None


def authorize(user, case_id, assignment):
    """Check the exact route on a scoped case. SQL requires both the selected and
    effective flags and checks access to printable calls before choosing direct.
    """
    primary = primary_state(case_id)
    if primary is None:
        raise Case.DoesNotExist
    state = rescreen_state(case_id)
    if (
        not primary.covered
        or state is None
        or state.primary_id != primary.head_id
        or state.stage != "clear"
    ):
        raise ValidationError(NEEDS_SCREEN, code="changed")
    roles = own_roles(user)
    if state.route == "direct":
        allowed = user.pk == primary.recorded_by_id and "cytotechnologist" in roles
    else:
        allowed = (
            state.route == "confirmation"
            and user.pk != primary.recorded_by_id
            and assignment is not None
            and assignment.pathologist_id == user.pk
            and is_pathologist(roles)
            and has_capability(user, SIGN_OUT_CAPABILITY)
            and has_capability(user, SUPERVISE_CYTOLOGY_CAPABILITY)
        )
    if not allowed:
        raise PermissionDenied(NOT_AUTHORIZED)
    return ReleaseState(primary, state)


@one_reading()
@sensitive_variables()
def read(user, case_id):
    """One authorized snapshot for the page, or the pre-factor check."""
    if not isinstance(user, User) or type(user.pk) is not int:
        raise PermissionDenied
    current = User.objects.filter(pk=user.pk).first()
    if current is None:
        raise PermissionDenied
    require_reviewer(current)
    case = Case.objects.only("number", "revision").get(pk=case_id, pk__in=readable_cases(current))
    assignment = Assignment.objects.filter(case_id=case_id, replaced_by__isnull=True).first()
    return Reading(current, case, assignment, authorize(current, case_id, assignment))


def hold_decision(state):
    """Actors are held in gate order. Hold the author even without a grant,
    then all choice parents by ID before the patient and case.
    """
    primary, review = state.primary, state.rescreen
    authority = authority_for(primary.recorded_by_id, lock=True)
    screen = GynecologyScreen.objects.only("interpretation_id", "adequacies").get(
        pk=primary.head_id
    )
    selections = {screen.interpretation_id, *screen.adequacies.values()}
    if review.result_interpretation_id is not None:
        selections.add(review.result_interpretation_id)
    heads = hold_choices(selections, compatible=True)
    if (
        (authority.pk if authority else None) != primary.authority_id
        or heads[screen.interpretation_id].pk != primary.effective_interpretation_id
        or (
            review.result_interpretation_id is not None
            and heads[review.result_interpretation_id].pk != review.result_effective_id
        )
    ):
        raise ValidationError(NEEDS_SCREEN, code="changed")


def hold_material(case_id, state):
    share_lock(Slide, Slide.objects.filter(part__case_id=case_id).values_list("pk", flat=True))
    share_lock(GynecologyScreen, [state.primary.head_id])
    share_lock(RescreenResult, [state.rescreen.result_id])
    share_lock(RescreenDecision, [state.rescreen.decision_id])


def recorded_at(screen_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_gynecology_recorded_at(%s)", [screen_id])
        return cursor.fetchone()[0]


def release_link(case_id, state):
    """Only save this inside the report write, immediately before Report."""
    return GynecologyRelease(
        case_id=case_id,
        screen_id=state.primary.head_id,
        result_id=state.rescreen.result_id,
        decision_id=state.rescreen.decision_id,
        route=state.rescreen.route,
        effective_interpretation_id=state.rescreen.effective_interpretation_id,
        authority_id=state.primary.authority_id,
    )


@sensitive_variables()
def _evidence(state, section):
    selected = {row["adequacy"]["revision_id"] for row in section["parts"]}
    heads = (
        GynecologyChoiceRevision.objects.filter(pk__in=selected)
        .order_by("pk")
        .values_list("pk", Func(F("pk"), function="catalog_gynecology_effective"))
    )
    # The signed body contains only the final interpretation. Bind the rest
    # of the private selection and review history in the keyed digest.
    primary = state.primary
    return {
        "rescreen": {
            key: document.iso_instant(value) if isinstance(value, datetime) else value
            for key, value in state.rescreen._asdict().items()
        },
        "authority": primary.authority_id,
        "interpretation": primary.effective_interpretation_id,
        "adequacies": list(heads),
        "history": primary.history_id,
        "moves": primary.move_sequence,
        "merges": primary.merge_sequence,
        "holds": primary.hold_sequence,
        "material": primary.material_sequence,
        "dispatches": primary.dispatch_sequence,
        "returns": primary.return_sequence,
    }


@sensitive_variables()
def _calls(user, case_id):
    if call_selectors.can_log(user):
        return document.call_log_for(case_id)
    # No printable conversation can take this route. Bind the ledger head
    # (including a void) without reading the restricted conversations.
    placement, revision = Lab.objects.values_list("call_log_placement", "call_log_revision").get(
        pk=1
    )
    sequence, recorded = call_selectors._head(case_id)
    return document.CallLog(None, (placement, revision, sequence), recorded)


@sensitive_variables()
def review(user, case, assignment, state, *, history, work, factors=None):
    """Same report sources and Seen aspects in the preview and under the issue locks."""
    if factors is None:
        factors = confirmation.read(user)
    destinations = copies.for_signing(case.pk)
    problems = []
    if not factors.password:
        problems.append(ValidationError(NO_PASSWORD, code="no_password"))
    if outstanding().filter(case_id=case.pk, target=None).exists():
        problems.append(ValidationError(OPEN_ORDER, code="not_ready"))
    laboratory = laboratory_address()
    if laboratory is None:
        problems.append(ValidationError(NO_LABORATORY, code="no_laboratory"))
    elif not laboratory:
        problems.append(ValidationError(NO_ADDRESS, code="no_address"))
    try:
        copies.check_selections(destinations)
    except ValidationError as exc:
        problems.append(exc)
    if laboratory is None:
        return Review(None, None, destinations, tuple(problems), factors.app)
    try:
        section = gynecology.project(
            case.pk,
            screen_id=state.primary.head_id,
            route=state.rescreen.route,
            interpretation_id=state.rescreen.interpretation_id,
        )
    except ValueError:
        raise ValidationError(NEEDS_SCREEN, code="changed") from None
    calls = _calls(user, case.pk)
    markers = marker_projection.project(case.pk)
    body = document.build(case.pk, calls=calls, markers=markers, gynecology=section)
    revisions = document.directory_revisions(case.pk, calls=calls, markers=markers)
    revisions["gynecology"] = _evidence(state, section)
    claim = Seen(
        reader=user.pk,
        case=case.pk,
        revision=case.revision,
        assignment=assignment.pk if assignment else None,
        history=history,
        issues=issue_sequence(case.pk),
        handoffs=handoffs(case.pk),
        work=work,
        sources=document.sources_claim(revisions, destinations),
        signer=document.signer_claim(user.pk, name_of(user)),
        content=document.seen_claim(body),
    )
    return Review(
        body,
        claim,
        destinations,
        tuple(problems),
        factors.app,
        calls.recorded_at,
        markers.recorded_at,
    )
