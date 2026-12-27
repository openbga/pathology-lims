"""When a case may be signed out, and by whom: the rules reports.services decides under its locks
and the sign page shows beforehand (reports.selectors.preview_content), from one reading each.

The case's pathologist signs it out: the case's current assignment is the signer, who holds the
Pathologist role itself and the capability Can sign out cases. The case's status is exactly Ready
for review (every slide checked, not sent back to histology): any other status is refused, an
earlier stage, Signed out, and any stage another app registers, so a cancelled case (Cancelled, a
closed stage tested before the others, pull request #19) is never signed out.
No deficiency holds the case or a part. Every remaining part is covered
by a diagnosis draft in force, every second review of the case is resolved or withdrawn
(signout.second_review), and the case has no report version yet. The signer's account has a
usable password, which signing asks for again. The laboratory's profile
is recorded with its address: the report names the place where the work was done (roadmap), so a
missing profile or a blank address refuses a sign-out as the other rules do.

A clinical case has no pathologist assigned and no diagnosis: any pathologist who may sign out
cases signs it, once every specimen in it has a test and every test a reviewed result
(clinical.status, reports.clinical_release).
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.views.decorators.debug import sensitive_variables

from accounts.roles import CAPABILITIES, SIGN_OUT_CAPABILITY
from cases.status import label_of
from further_work.status import FURTHER_WORK
from histology.status import READY_FOR_REVIEW
from signout.permissions import is_pathologist
from signout.selectors import pathologist_label

from .stage import SIGNED_OUT

NOT_ALLOWED = "Only an account that holds the Pathologist role signs out a case."
NO_CAPABILITY = f"Signing out needs an explicit permission: {CAPABILITIES[SIGN_OUT_CAPABILITY]}."
NOT_ASSIGNED = "This case has no pathologist. Take it, or ask for it to be assigned to you, first."
NOT_YOURS = "This case is assigned to {person}: only the case's pathologist signs it out."
ALREADY = "This case is signed out already: its report is {number}."
NOT_READY = (
    "This case is {status}: only a case that is Ready for review (every slide checked, not sent "
    "back to histology) is signed out."
)
CLINICAL_NOT_READY = (
    "This case is {status}: a clinical case is signed out once every test has a reviewed result."
)
UNTESTED = (
    "Order a test on each specimen, or reject the specimen. No test was ordered on: "
    "specimen {parts}."
)
UNREVIEWED = "Each test needs a reviewed result, or its order cancelled. Waiting: {tests}."
NOTHING_TO_REPORT = (
    "No test stands on a specimen of this case, so there is no result to report. Order a test, or "
    "cancel the case."
)
HELD = "Resolve all requisition holds on this case and its parts before sign-out."
NOT_COVERED = "Every part still in review needs a diagnosis. Without one: part {parts}."
OPEN_REVIEWS = "Resolve or withdraw each open second review before sign-out. Open: {count}."
NO_PASSWORD = (
    "Your account has no password, so it cannot sign. Set a password on Change password first."
)
NO_LABORATORY = (
    "The laboratory's profile is not recorded, so the report has no laboratory to name. Ask an "
    "administrator to record it."
)
NO_ADDRESS = (
    "The laboratory's address is not recorded, so the report cannot name where the work was "
    "done. Ask an administrator to record it on the laboratory profile."
)


def laboratory_address():
    """The laboratory profile's address lines as the report prints them, read now: None when the
    profile is not recorded, [] when its address is blank."""
    from core.models import Lab

    lab = Lab.objects.filter(pk=1).first()
    return None if lab is None else list(lab.address_lines)


def refusals(
    *,
    signer_pk,
    roles,
    capability,
    status,
    assignment,
    uncovered,
    holding,
    signed_number,
    laboratory,
    password=True,
    consultation=False,
    reviewing=0,
    clinical=None,
):
    """Why account `signer_pk` may not sign out a case now, from one reading: a list of exceptions,
    the one a sign-out raises first (empty: it may). `roles` are the account's own role names (not
    expanded by the Administrator role); `capability` whether it holds Can sign out cases;
    `status` the case's status code; `assignment` its current Assignment (with its pathologist) or
    None; `uncovered` the letters of its parts no draft in force covers, in letter order;
    `signed_number` the number of its signed version, or None; `laboratory` the laboratory's
    address lines (laboratory_address: None for no profile); `password` whether the account has a
    usable password, which a signature asks for again; `reviewing` how many of the case's second
    reviews are open (signout.second_review.open_count); `clinical` what a clinical case still
    waits for (reports.clinical_release.outstanding), or None for any other case. A clinical case
    has no assignment and no diagnosis, so neither is asked of it."""
    found = []
    if not is_pathologist(roles):
        found.append(PermissionDenied(NOT_ALLOWED))
    if not capability:
        found.append(PermissionDenied(NO_CAPABILITY))
    if not password:
        found.append(ValidationError(NO_PASSWORD, code="no_password"))
    if signed_number is not None or status == SIGNED_OUT:
        found.append(ValidationError(ALREADY.format(number=signed_number or ""), code="signed"))
        return found
    if holding:
        found.append(ValidationError(HELD, code="held"))
    if clinical is not None:
        found.extend(_clinical_refusals(status, clinical))
    elif status != READY_FOR_REVIEW:
        why = NOT_READY.format(status=label_of(status))
        if consultation:
            why = (
                f"This consultation is {label_of(status)}. Check the remaining material and any "
                "open send-back. The case must be Ready for review."
            )
        if status == FURTHER_WORK:
            why = (
                "Further work is open. Complete or cancel each open order before signing out. "
                "The case must be Ready for review."
            )
        found.append(ValidationError(why, code="not_ready"))
    if clinical is None and assignment is None:
        found.append(ValidationError(NOT_ASSIGNED, code="not_assigned"))
    elif clinical is None and assignment.pathologist_id != signer_pk:
        person = pathologist_label(assignment.pathologist)
        found.append(ValidationError(NOT_YOURS.format(person=person), code="not_yours"))
    if clinical is None and uncovered:
        found.append(ValidationError(NOT_COVERED.format(parts=", ".join(uncovered)), code="parts"))
    if reviewing:
        found.append(ValidationError(OPEN_REVIEWS.format(count=reviewing), code="reviews"))
    if laboratory is None:
        found.append(ValidationError(NO_LABORATORY, code="no_laboratory"))
    elif not laboratory:
        found.append(ValidationError(NO_ADDRESS, code="no_address"))
    return found


def _clinical_refusals(status, clinical):
    if clinical.untested:
        parts = ", ".join(clinical.untested)
        yield ValidationError(UNTESTED.format(parts=parts), code="untested")
    if clinical.waiting:
        tests = ", ".join(clinical.waiting)
        yield ValidationError(UNREVIEWED.format(tests=tests), code="unreviewed")
    if clinical.nothing and not clinical.untested:
        yield ValidationError(NOTHING_TO_REPORT, code="nothing")
    if status != READY_FOR_REVIEW and not (
        clinical.untested or clinical.waiting or clinical.nothing
    ):
        why = CLINICAL_NOT_READY.format(status=label_of(status))
        yield ValidationError(why, code="not_ready")


def message_of(refusal):
    """A refusal's words."""
    if isinstance(refusal, ValidationError):
        return " ".join(refusal.messages)
    return str(refusal)


@sensitive_variables()
def checked_text(value, name, limit, *, required=True):
    """Normalize entered report and delivery text before comparing or saving it."""
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError({name: "Enter text."})
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError({name: "Enter valid text."}) from None
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if required and not value:
        raise ValidationError({name: "This field is required."})
    if len(value) > limit:
        raise ValidationError({name: f"Use at most {limit} characters."})
    return value
