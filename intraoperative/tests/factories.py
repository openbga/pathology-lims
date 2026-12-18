"""Create synthetic consultation history through the same services as the staff pages."""

from clients.models import Clinician, ClinicianAffiliation
from intraoperative import selectors, services
from intraoperative.models import Kind, Outcome
from reports.call_selectors import available_affiliations, call_review
from reports.calls import record_call


def receipt(actor, case, part=None, **changes):
    part = part if part is not None else case.parts.order_by("sequence").first()
    values = {
        "actor": actor,
        "case_id": case.pk,
        "part_id": getattr(part, "pk", part),
        "kind": Kind.GROSS,
        "received_at": case.received_at,
        "received_by_id": actor.pk,
        "seen": selectors.review(actor, case.pk, "receive").seen,
    }
    return services.receive(**(values | changes))


def conversation(actor, case, **changes):
    if "affiliation_id" not in changes and "contact_id" not in changes:
        link = available_affiliations(actor, case.pk).first()
        if link is None:
            recipient = Clinician.objects.create(given_names="Cory", family_name="Example")
            link = ClinicianAffiliation.objects.create(clinician=recipient, client=case.client)
        changes["affiliation_id"] = link.pk
    prior = changes.get("supersedes_id")
    values = {
        "actor": actor,
        "case_id": case.pk,
        "finding_id": None,
        "speaker_id": actor.pk,
        "method": "phone",
        "occurred_at": case.received_at,
        "message": "Discussed the synthetic consultation.",
        "read_back": False,
        "seen": call_review(actor, case.pk, "correct" if prior else "record", prior).seen,
    }
    return record_call(**(values | changes))


def result(actor, receipt, **changes):
    case = receipt.entry.case
    if "call_id" not in changes:
        changes["call_id"] = conversation(actor, case, occurred_at=receipt.received_at).pk
    values = {
        "actor": actor,
        "case_id": case.pk,
        "entry_id": receipt.entry_id,
        "preliminary": "Synthetic preliminary wording.",
        "seen": selectors.review(actor, case.pk, "result", receipt.entry_id).seen,
    }
    return services.record_result(**(values | changes))


def correlation(actor, result, **changes):
    case_id = result.entry.case_id
    values = {
        "actor": actor,
        "case_id": case_id,
        "entry_id": result.entry_id,
        "outcome": Outcome.AGREEMENT,
        "seen": selectors.review(actor, case_id, "correlate", result.entry_id).seen,
    }
    return services.correlate(**(values | changes))
