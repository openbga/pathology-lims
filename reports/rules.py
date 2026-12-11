"""When a case may be signed out, and by whom: the rules reports.services decides under its locks
and the sign page shows beforehand (reports.selectors.preview_content), from one reading each.

The case's pathologist signs it out: the case's current assignment is the signer, who holds the
Pathologist role itself and the capability Can sign out cases. The case's status is exactly Ready
for review (every slide checked, not sent back to histology): any other status is refused, an
earlier stage, Signed out, and any stage another app registers, so a cancelled case (Cancelled, a
closed stage tested before the others, pull request #19) is never signed out. Every part is covered
by a diagnosis draft in force, and the case has no report version yet.
"""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.roles import CAPABILITIES, SIGN_OUT_CAPABILITY
from cases.status import label_of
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
NOT_COVERED = "Every part needs a diagnosis before sign-out. Without one: part {parts}."


def refusals(*, signer_pk, roles, capability, status, assignment, uncovered, signed_number):
    """Why account `signer_pk` may not sign out a case now, from one reading: a list of exceptions,
    the one a sign-out raises first (empty: it may). `roles` are the account's own role names (not
    expanded by the Administrator role); `capability` whether it holds Can sign out cases;
    `status` the case's status code; `assignment` its current Assignment (with its pathologist) or
    None; `uncovered` the letters of its parts no draft in force covers, in letter order;
    `signed_number` the number of its signed version, or None."""
    found = []
    if not is_pathologist(roles):
        found.append(PermissionDenied(NOT_ALLOWED))
    if not capability:
        found.append(PermissionDenied(NO_CAPABILITY))
    if signed_number is not None or status == SIGNED_OUT:
        found.append(ValidationError(ALREADY.format(number=signed_number or ""), code="signed"))
        return found
    if status != READY_FOR_REVIEW:
        found.append(ValidationError(NOT_READY.format(status=label_of(status)), code="not_ready"))
    if assignment is None:
        found.append(ValidationError(NOT_ASSIGNED, code="not_assigned"))
    elif assignment.pathologist_id != signer_pk:
        person = pathologist_label(assignment.pathologist)
        found.append(ValidationError(NOT_YOURS.format(person=person), code="not_yours"))
    if uncovered:
        found.append(ValidationError(NOT_COVERED.format(parts=", ".join(uncovered)), code="parts"))
    return found


def message_of(refusal):
    """A refusal's words."""
    if isinstance(refusal, ValidationError):
        return " ".join(refusal.messages)
    return str(refusal)
