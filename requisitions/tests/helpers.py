"""Issue the evidence a fresh form would carry unless a test keeps an older reading."""

from django.utils import timezone

from attachments.inspection import inspect_bytes
from histology.services import gross_part
from requisitions import selectors, services


def raising(actor, case, reason, part=None, **overrides):
    return {
        "actor": actor,
        "case_id": case.pk,
        "shown": selectors.evidence(actor, case.pk, "raise"),
        "part_id": part.pk if part else None,
        "reason_id": reason.pk,
        "reason_revision": reason.revision,
        "holding": True,
        "specimen_failure": False,
        "note": "Internal intake note.",
        **overrides,
    }


def raised(*args, **kwargs):
    return services.raise_deficiency(**raising(*args, **kwargs))


def deciding(actor, issue, outcome="accept", **overrides):
    report = issue.specimen_failure or outcome == "reject"
    return {
        "actor": actor,
        "case_id": issue.case_id,
        "shown": selectors.evidence(actor, issue.case_id, "decide", issue.pk),
        "deficiency_id": issue.pk,
        "outcome": outcome,
        "note": "Internal decision note.",
        "condition": "Container was leaking." if report else "",
        "disposition": "Specimen reviewed at receipt." if report else "",
        **overrides,
    }


def decided(*args, **kwargs):
    return services.decide(**deciding(*args, **kwargs))


def contact(actor, subject, participant=None, **changes):
    oral = subject._meta.model_name == "oralrequest"
    args = {
        "actor": actor,
        "case_id": subject.case_id,
        "shown": selectors.evidence(
            actor, subject.case_id, "solicit" if oral else "contact", subject.pk
        ),
        "staff_id": actor.pk,
        "client_contact_id": participant.pk if participant else None,
        "oral_request_id" if oral else "deficiency_id": subject.pk,
        "occurred_at": timezone.now(),
        "method": "phone",
        "result": "reached" if participant else "attempted",
        **changes,
    }
    return services.record_contact(**args)


def oral(actor, case, **changes):
    args = {
        "actor": actor,
        "case_id": case.pk,
        "shown": selectors.evidence(actor, case.pk, "oral"),
        "requested_at": case.received_at,
        "reason": "Corrected the recorded request method.",
        **changes,
    }
    return services.record_oral_request(**args)


def authorizing(actor, request):
    return {
        "actor": actor,
        "case_id": request.case_id,
        "shown": selectors.evidence(actor, request.case_id, "authorize", request.pk),
        "oral_request_id": request.pk,
        "files": [inspect_bytes("invented-authorization.txt", b"synthetic authorization")],
    }


def withdrawing(actor, request, file, *, reason="Wrong file"):
    return {
        "actor": actor,
        "attachment_id": file.pk,
        "shown": selectors.evidence(
            actor, request.case_id, "withdraw", request.pk, file_pk=file.pk
        ),
        "reason": reason,
    }


def gross(actor, part, blocks=()):
    return gross_part(
        actor=actor,
        case_id=part.case_id,
        part_id=part.pk,
        description="Synthetic gross observation.",
        submission="entire" if blocks else "none",
        tissue_kept=False,
        blocks=blocks,
    )
