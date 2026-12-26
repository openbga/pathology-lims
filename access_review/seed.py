"""Open an example case as the demonstration supervisor. Signing requires a real interaction."""

from types import SimpleNamespace

from accounts.models import User
from cases.models import Case
from cases.seed import demo_cases
from cases.selectors import case_facts
from core import access
from core.models import AccessKind, AccessRecord


def seed_setup(ctx):
    pass


def seed_records(ctx):
    reader = User.objects.filter(username="demo_supervisor", is_active=True).first()
    if (
        not reader
        or reader.client_id is not None
        or not reader.groups.filter(name="supervisor").exists()
    ):
        return
    for case in demo_cases(["DEMO-REQ-003", "DEMO-REQ-005"]).values():
        if AccessRecord.objects.filter(
            account=reader,
            kind=AccessKind.RECORD,
            object_type="cases.case",
            object_id=str(case.pk),
        ).exists():
            continue
        facts = case_facts(reader, case.pk, clinical=True)
        if facts is not None:
            request = SimpleNamespace(user=reader)
            access.note(
                request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk
            )
            access.write(request)
