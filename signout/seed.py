"""Synthetic assignments for the demonstration, so the Worklist shows both its groups.

demo_pathologist takes DEMO-REQ-003, the case the histology seed leaves ready for review, and
demo_pathologists_assistant assigns DEMO-REQ-013 and DEMO-REQ-014, still in histology, to
demo_pathologist. The other open cases stay unassigned. This seed records nothing but assignments:
it never takes a histology step, so a case a visitor changed is left as it is.

Each assignment runs in its own savepoint through the audited services, skipped when the
laboratory's setup refuses it; a case that has an assignment already (from an earlier run, or made
by someone since) is left as it is, so a second run changes nothing. The cases come from a run
that seeded them (cases.seed)."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.models import Case

from .models import Assignment
from .services import assign_case, take_case

TAKEN = ("DEMO-REQ-003",)
ASSIGNED = ("DEMO-REQ-013", "DEMO-REQ-014")


def seed_setup(ctx):
    pass


def _account(username):
    return User.objects.filter(username=username, is_active=True).first()


def _step(ctx, what, run):
    try:
        with transaction.atomic():
            run()
    except PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write(f"Skipped {what}: the setup refused it.")
        return False
    return True


def seed_records(ctx):
    cases = {
        case.submitter_reference: case
        for case in Case.objects.filter(
            is_demonstration=True, submitter_reference__in=(*TAKEN, *ASSIGNED)
        ).order_by("pk")
    }
    if not cases:
        return
    pathologist = _account("demo_pathologist")
    assistant = _account("demo_pathologists_assistant")
    if pathologist is None:
        return
    for ref in (*TAKEN, *ASSIGNED):
        case = cases.get(ref)
        if case is None or Assignment.objects.filter(case=case).exists():
            continue  # assigned by an earlier run, or by someone since
        if ref in TAKEN:
            run = lambda case=case: take_case(actor=pathologist, case_id=case.pk, seen=None)  # noqa: E731
        elif assistant is not None:
            run = lambda case=case: assign_case(  # noqa: E731
                actor=assistant, case_id=case.pk, pathologist=pathologist.pk, seen=None
            )
        else:
            continue
        _step(ctx, f"the demonstration assignment of {case}", run)
