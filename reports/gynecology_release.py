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
from cytology.models import GynecologyScreen
from cytology.permissions import require_reviewer
from cytology.primary import PrimaryState, primary_state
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
class Reading:
    user: User
    case: Case
    assignment: Assignment | None
    state: PrimaryState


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
    state = primary_state(case_id)
    if state is None:
        raise Case.DoesNotExist
    if not state.covered:
        raise ValidationError(NEEDS_SCREEN, code="changed")
    roles = own_roles(user)
    if state.route == "direct":
        allowed = user.pk == state.recorded_by_id and "cytotechnologist" in roles
    else:
        allowed = (
            state.route == "confirmation"
            and user.pk != state.recorded_by_id
            and assignment is not None
            and assignment.pathologist_id == user.pk
            and is_pathologist(roles)
            and has_capability(user, SIGN_OUT_CAPABILITY)
            and has_capability(user, SUPERVISE_CYTOLOGY_CAPABILITY)
        )
    if not allowed:
        raise PermissionDenied(NOT_AUTHORIZED)
    return state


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
    authority = authority_for(state.recorded_by_id, lock=True)
    screen = GynecologyScreen.objects.only("interpretation_id", "adequacies").get(pk=state.head_id)
    heads = hold_choices((screen.interpretation_id, *screen.adequacies.values()), compatible=True)
    decision_id = authority.pk if authority else None
    effective_id = heads[screen.interpretation_id].pk
    if decision_id != state.authority_id or effective_id != state.effective_interpretation_id:
        raise ValidationError(NEEDS_SCREEN, code="changed")


def hold_material(case_id, screen_id):
    share_lock(Slide, Slide.objects.filter(part__case_id=case_id).values_list("pk", flat=True))
    share_lock(GynecologyScreen, [screen_id])


def recorded_at(screen_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_gynecology_recorded_at(%s)", [screen_id])
        return cursor.fetchone()[0]


def release_link(case_id, state):
    """Only save this inside the report write, immediately before Report."""
    return GynecologyRelease(
        case_id=case_id,
        screen_id=state.head_id,
        route=state.route,
        effective_interpretation_id=state.effective_interpretation_id,
        authority_id=state.authority_id,
    )


@sensitive_variables()
def _evidence(state, section):
    selected = {row["adequacy"]["revision_id"] for row in section["parts"]}
    heads = (
        GynecologyChoiceRevision.objects.filter(pk__in=selected)
        .order_by("pk")
        .values_list("pk", Func(F("pk"), function="catalog_gynecology_effective"))
    )
    # The body already binds every original selection, slide, name and time.
    return {
        "screen": state.head_id,
        "route": state.route,
        "authority": state.authority_id,
        "interpretation": state.effective_interpretation_id,
        "adequacies": list(heads),
        "history": state.history_id,
        "moves": state.move_sequence,
        "merges": state.merge_sequence,
        "holds": state.hold_sequence,
        "material": state.material_sequence,
        "dispatches": state.dispatch_sequence,
        "returns": state.return_sequence,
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
        section = gynecology.project(case.pk, screen_id=state.head_id, route=state.route)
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
