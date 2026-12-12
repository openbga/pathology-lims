"""Invented editorial examples that contain no case details."""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from catalog.models import Procedure
from core.demo import is_sealed
from core.models import Lab

from .models import Scope, Snippet, Target
from .services import create_snippet

EXAMPLES = (
    ("demo_supervisor", Scope.SHARED, Target.GROSS, "DEMO-NOTE", None, "Demonstration entry."),
    (
        "demo_supervisor",
        Scope.SHARED,
        Target.GROSS,
        "DEMO-NOTE",
        "PUNCH",
        "Demonstration entry for this part.",
    ),
    (
        "demo_pathologist",
        Scope.PERSONAL,
        Target.DIAGNOSIS,
        "DEMO-NOTE",
        None,
        "Demonstration text.",
    ),
    (
        "demo_pathologist",
        Scope.PERSONAL,
        Target.MICROSCOPIC,
        "DEMO-NOTE",
        None,
        "Demonstration description.",
    ),
    (
        "demo_supervisor",
        Scope.SHARED,
        Target.COMMENT,
        "DEMO-NOTE",
        None,
        "Demonstration comment.",
    ),
)


def seed_setup(ctx):
    lab = Lab.objects.filter(pk=1).first()
    if lab is None or not is_sealed(lab):
        return
    accounts = User.objects.in_bulk({example[0] for example in EXAMPLES}, field_name="username")
    procedures = Procedure.objects.filter(is_active=True).in_bulk(
        {example[4] for example in EXAMPLES if example[4]}, field_name="code"
    )
    for username, scope, target, code, procedure_code, text in EXAMPLES:
        actor = accounts.get(username)
        procedure = procedures.get(procedure_code)
        if actor is None or (procedure_code and procedure is None):
            continue
        owner_id = actor.pk if scope == Scope.PERSONAL else None
        procedure_id = procedure.pk if procedure else None
        if Snippet.objects.filter(
            owner_id=owner_id, target=target, code=code, procedure_id=procedure_id
        ).exists():
            continue
        try:
            create_snippet(
                actor, scope=scope, target=target, code=code, text=text, procedure_id=procedure_id
            )
        except ValidationError, PermissionDenied:
            # An existing deployment may have changed its demonstration setup or accounts.
            continue


def seed_records(ctx):
    pass
