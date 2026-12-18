"""Synthetic screening records through the same services and evidence as the pages."""

from catalog.gynecology import authority_for, create_choice, decide_authority
from catalog.models import CaseKind, CaseType, GynecologyKind
from cytology.gynecology import record_history
from cytology.primary import record_primary, review
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import done

from .screen_helpers import direct
from .test_gynecology_history import form as history_form


def ready_case(accessioner, accession_args, screener, histotechnologist, he, *, parts=2):
    kind, _ = CaseType.objects.get_or_create(
        code="LOCALG",
        defaults={
            "name": "Local gynecologic record",
            "kind": CaseKind.GYN_CYTOLOGY,
            "prefix": "YG",
        },
    )
    args = accession_args(case_type=kind)
    first = args["parts"][0]
    args["parts"] = [{**first, "site_text": f"Source {n + 1}"} for n in range(parts)]
    case = accession_case(actor=accessioner, **args)
    data = history_form(accessioner, case)
    items = list(case.parts.order_by("sequence"))
    for part in items[1::2]:
        data["preparations"][part.pk] = "liquid_based"
    record_history(**data)
    slides = [direct(screener, part, he, data["preparations"][part.pk]) for part in items]
    done(histotechnologist, case, *slides)
    return case


def choices(supervisor, *, allow_release=True, is_negative=True, suffix=""):
    interpretation = create_choice(
        actor=supervisor,
        kind=GynecologyKind.INTERPRETATION,
        code=f"I1{suffix}",
        wording=f"Example selection {suffix or 'one'}",
        is_negative=is_negative,
        allow_release=allow_release,
    )
    adequacy = create_choice(
        actor=supervisor,
        kind=GynecologyKind.ADEQUACY,
        code=f"A1{suffix}",
        wording=f"Example description {suffix or 'one'}",
    )
    return interpretation.revisions.get(), adequacy.revisions.get()


def grant(supervisor, screener, granted=True):
    previous = authority_for(screener.pk)
    return decide_authority(
        actor=supervisor,
        user_id=screener.pk,
        expected_revision=previous.sequence if previous else 0,
        granted=granted,
        reason="Synthetic release decision.",
    )


def form(
    screener,
    case,
    interpretation=None,
    adequacy=None,
    *,
    action="screen",
    reason="",
    higher_risk=False,
):
    reading = review(screener, case.pk)
    evidence = {
        "screen": reading.evidence,
        "correct": reading.correction_evidence,
        "void": reading.void_evidence,
    }[action]
    assert evidence
    args = dict(actor=screener, case_id=case.pk, evidence=evidence, action=action, reason=reason)
    if higher_risk:
        args["higher_risk"] = higher_risk
    if action != "void":
        args["interpretation_id"] = interpretation.pk
        args["adequacies"] = {
            part.part_id: adequacy.pk for part in reading.parts if not part.rejected
        }
    return args


def screen(screener, case, interpretation=None, adequacy=None, **kwargs):
    return record_primary(**form(screener, case, interpretation, adequacy, **kwargs))


def revise(supervisor, revision, **changes):
    from catalog.gynecology import update_choice

    choice = update_choice(
        actor=supervisor,
        choice_id=revision.choice_id,
        expected_revision=revision.sequence,
        reason="Synthetic catalog edit.",
        **changes,
    )
    return choice.revisions.get(sequence=choice.revision)
