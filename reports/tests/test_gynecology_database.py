"""Even a matching signature cannot substitute for an authorized current screen."""

import hashlib
from copy import deepcopy
from datetime import timedelta

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from core.models import SignOff
from core.signoffs import name_of
from cytology.models import GynecologyScreen, GynecologyScreenSlide
from cytology.primary import primary_state
from cytology.rescreen import rescreen_state
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, grant, revise, screen
from reports import content, gynecology, selectors
from reports.models import GynecologyRelease, Report, ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import grant_sign_out, nothing_signed, sign
from reports.tests.gynecology_helpers import issue, issue_before_rescreen, supervise
from reports.tests.test_addendum_database import raw_addendum
from reports.tests.test_addendum_database import raw_document as addition
from reports.tests.test_cytology_database import changed
from reports.tests.test_database import at_commit, insert_file, insert_version, run
from reports.tests.test_gynecology_release import assign
from reports.tests.test_gynecology_release import direct as direct
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_review_round1_storage import archive, migrate, restore_release
from signout.models import Assignment

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

RULE = "reports_reportversion_reviewed_gynecology"
PRIOR = ("reports", "0019_gynecology_gates")


def link_data(case):
    state = primary_state(case.pk)
    review = rescreen_state(case.pk)
    return {
        "case_id": case.pk,
        "screen_id": state.head_id,
        "route": review.route,
        "effective_interpretation_id": review.effective_interpretation_id,
        "authority_id": state.authority_id,
        "result_id": review.result_id,
        "decision_id": review.decision_id,
    }


def original(case, actor, at):
    state = rescreen_state(case.pk)
    section = gynecology.project(
        case.pk,
        screen_id=state.primary_id,
        route=state.route,
        interpretation_id=state.interpretation_id,
    )
    return content.signed(
        content.build(case.pk, gynecology=section),
        signer_id=actor.pk,
        signer_name=name_of(actor),
        signed_at=at,
    )


def test_link_and_report_must_match_in_both_directions(ready, direct, case, screener, supervisor):
    link = link_data(ready)
    for difference in (
        {"case_id": case.pk},
        {"screen_id": direct.pk + 1},
        {"route": "confirmation"},
        {"authority_id": None},
        {"result_id": None},
        {"effective_interpretation_id": next(iter(direct.adequacies.values()))},
    ):
        with pytest.raises(IntegrityError) as refusal, transaction.atomic():
            GynecologyRelease.objects.create(**(link | difference))
        assert refusal.value.__cause__.diag.constraint_name == "reports_gynecology_link"
    with pytest.raises(IntegrityError) as refusal, transaction.atomic():
        GynecologyRelease.objects.create(**link)
        at_commit()
    assert refusal.value.__cause__.diag.constraint_name == "reports_gynecology_release_has_report"
    with pytest.raises(IntegrityError) as refusal, transaction.atomic():
        Report.objects.create(case=ready)
    assert refusal.value.__cause__.diag.constraint_name == "reports_gynecology_gate"
    with pytest.raises(IntegrityError) as refusal, transaction.atomic():
        GynecologyRelease.objects.create(**link)
        grant(supervisor, screener, False)
        Report.objects.create(case=ready)
    assert refusal.value.__cause__.diag.constraint_name == "reports_gynecology_gate"
    # A single SQL statement still has to check both sides. A valid link
    # cannot accompany an unrelated report or escape its own foreign key.
    sql = """
        WITH proposed AS (
            INSERT INTO reports_gynecologyrelease
                (case_id, screen_id, route, effective_interpretation_id, authority_id,
                 result_id, decision_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING case_id
        )
        INSERT INTO reports_report (case_id) SELECT %s FROM proposed
    """
    with pytest.raises(IntegrityError), transaction.atomic():
        run(sql, [*link.values(), case.pk])
        at_commit("reports_gynecology_release_has_report")
    with pytest.raises(IntegrityError), transaction.atomic():
        run(sql, [*(link | {"case_id": case.pk}).values(), ready.pk])
    assert nothing_signed() and not GynecologyRelease.objects.exists()


def test_raw_original_checks_the_full_document_and_keeps_material_closed(
    ready, direct, screener, signer, supervisor
):
    at = timezone.now()
    valid = original(ready, screener, at)
    section = valid["gynecology"]
    link = link_data(ready)
    root = ("gynecology",)
    part = (*root, "parts", 0)
    slide = (*part, "slides", 0)
    for path, value in (
        (root, None),
        ((*root, "format"), "pl.gynecology/2"),
        ((*root, "screen_id"), float(direct.pk)),
        ((*root, "screen_id"), str(direct.pk)),
        ((*root, "route"), "confirmation"),
        ((*root, "screener", "id"), float(screener.pk)),
        ((*root, "screener", "name"), "Another reader"),
        ((*root, "screened_at"), content.local_instant(at + timedelta(seconds=1))),
        ((*root, "screened_at"), "2026-01-01"),
        ((*root, "reason"), "Private text"),
        ((*root, "interpretation", "revision_id"), float(direct.interpretation_id)),
        ((*root, "interpretation", "choice_id"), "1"),
        ((*root, "interpretation", "is_negative"), 1),
        ((*root, "interpretation", "allow_release"), False),
        ((*root, "interpretation", "code"), "OTHER"),
        ((*root, "interpretation", "wording"), "Changed result."),
        ((*root, "parts"), section["parts"][::-1]),
        ((*part, "part_id"), float(section["parts"][0]["part_id"])),
        ((*part, "part_revision"), 1.0),
        ((*part, "preparation"), "Liquid-based"),
        ((*part, "adequacy", "sequence"), 1.0),
        ((*part, "adequacy", "wording"), "Changed description."),
        ((*part, "slides"), []),
        ((*slide, "slide_id"), float(section["parts"][0]["slides"][0]["slide_id"])),
        ((*slide, "number"), 1.0),
        ((*slide, "revision"), 100),
        ((*slide, "code"), "A-2"),
        ((*root, "review", "version"), f"{ready.number}-R2"),
        ((*root, "review", "signer", "id"), float(screener.pk)),
        ((*root, "review", "signed_at"), section["screened_at"]),
        (("parts", 0, "site"), "Wrong source"),
        (("diagnoses", 0, "parts"), ["A"]),
        (("diagnoses", 0, "diagnosis"), "Different example."),
        (("diagnoses", 0, "comment"), "Extra comment."),
        (("signature", "signer", "id"), float(screener.pk)),
        (("version", "sequence"), 1.0),
        (("laboratory", "address"), []),
        (("history",), "Private answer."),
    ):
        with pytest.raises(IntegrityError) as refusal, transaction.atomic():
            GynecologyRelease.objects.create(**link)
            insert_version(ready, screener, document=changed(valid, path, value), at=at)
        assert refusal.value.__cause__.diag.constraint_name == RULE, path
    for token in (f'"screen_id":{direct.pk}e0', f'"screen_id":1,"screen_id":{direct.pk}'):
        text = content.canonical(valid).replace(f'"screen_id":{direct.pk}', token)
        row = {"content": text, "content_sha256": hashlib.sha256(text.encode()).hexdigest()}
        with pytest.raises(IntegrityError), transaction.atomic():
            GynecologyRelease.objects.create(**link)
            insert_version(ready, screener, document=valid, row=row, at=at)
    assert nothing_signed() and not GynecologyRelease.objects.exists()
    GynecologyRelease.objects.create(**link)
    key, _ = insert_version(ready, screener, document=valid, at=at)
    insert_file(key)
    at_commit()
    assert selectors.version_content(supervisor, valid["version"]["number"]) == valid
    for sql in (
        "UPDATE reports_gynecologyrelease SET route = route",
        "DELETE FROM reports_gynecologyrelease",
        "UPDATE histology_slide SET revision = revision + 1",
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            run(sql)
    with pytest.raises(IntegrityError) as refusal, transaction.atomic():
        Assignment.objects.create(case=ready, sequence=1, assigned_by=signer, pathologist=signer)
    assert refusal.value.__cause__.diag.constraint_name == "reports_gynecology_assignment"
    assert ReportVersion.objects.get().pk == key


def test_even_a_correct_direct_signature_must_name_the_current_author(
    ready, direct, screener, supervisor, make_user
):
    other = make_user("other-author", "cytotechnologist")
    grant(supervisor, other)
    at = timezone.now()
    with pytest.raises(IntegrityError) as refusal, transaction.atomic():
        GynecologyRelease.objects.create(**link_data(ready))
        insert_version(ready, other, document=original(ready, other, at), at=at)
    assert refusal.value.__cause__.diag.constraint_name == RULE
    for change in ("withdrawal", "position", "void"):
        with pytest.raises(IntegrityError) as refusal, transaction.atomic():
            document = original(ready, screener, at)
            GynecologyRelease.objects.create(**link_data(ready))
            report = Report.objects.create(case=ready)
            if change == "withdrawal":
                grant(supervisor, screener, False)
            elif change == "position":
                revise(supervisor, direct.interpretation, position=3)
            else:
                screen(screener, ready, action="void", reason="Withdraw example.")
            insert_version(ready, screener, report_id=report.pk, document=document, at=at)
        assert refusal.value.__cause__.diag.constraint_name == RULE
    assert nothing_signed() and not GynecologyRelease.objects.exists()


@pytest.mark.parametrize(
    "change", ["self", "unassigned", "other", "expired", "missing", "role", "clock"]
)
def test_raw_confirmation_needs_the_assigned_supervisor_and_both_grants(
    ready, screener, supervisor, signer, viewer_signer, change
):
    screen(screener, ready, *choices(supervisor, is_negative=False, allow_release=False))
    supervise(signer)
    if change == "self":
        screener.groups.add(signer.groups.get(name="pathologist"))
        signer = supervise(grant_sign_out(screener))
    at = timezone.now()
    if change != "unassigned":
        assign(ready, supervisor, viewer_signer if change == "other" else signer)
    if change == "expired":
        CapabilityEnd.objects.create(
            user=signer,
            permission=signer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY),
            ends_at=timezone.now() - timedelta(days=1),
        )
    elif change == "missing":
        signer.user_permissions.remove(signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY))
    elif change == "role":
        signer.groups.clear()
    if change != "clock":
        at = timezone.now()
    valid = original(ready, signer, at)
    with pytest.raises(IntegrityError) as refusal, transaction.atomic():
        GynecologyRelease.objects.create(**link_data(ready))
        insert_version(ready, signer, document=valid, at=at)
    assert refusal.value.__cause__.diag.constraint_name == RULE
    assert nothing_signed() and not GynecologyRelease.objects.exists()


def test_raw_addition_preserves_signed_review_and_generated_diagnosis(
    ready, direct, screener, signer
):
    made = issue(screener, ready)
    target = ReportVersion.objects.with_content().get(pk=made.pk)
    valid = addition(target, signer)
    for path, value in (
        (("gynecology", "review", "signer", "id"), float(screener.pk)),
        (("gynecology", "route"), "confirmation"),
        (("gynecology", "parts", 0, "slides", 0, "number"), 1.0),
        (("diagnoses", 0, "diagnosis"), "New wording."),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_addendum(target, signer, document=changed(valid, path, value))
    forged = deepcopy(valid)
    forged["gynecology"]["interpretation"]["wording"] = "New wording."
    forged["diagnoses"] = gynecology.diagnoses(forged["gynecology"])
    with pytest.raises(IntegrityError), transaction.atomic():
        raw_addendum(target, signer, document=forged)
    key = raw_addendum(target, signer)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).supplements_id == made.pk


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_existing_screenings_and_ordinary_releases_and_refuses_data_loss(
    ready, supervisor, screener, signer, drafted
):
    grant(supervisor, screener)
    direct = screen(screener, ready, *choices(supervisor))
    sign(signer, drafted)
    saved = archive(
        GynecologyScreen, GynecologyScreenSlide, Report, ReportVersion, ReportFile, SignOff
    )
    with restore_release():
        migrate(PRIOR)
        assert GynecologyRelease._meta.db_table not in connection.introspection.table_names()
        with pytest.raises(IntegrityError) as refusal, transaction.atomic():
            Report.objects.create(case=ready)
        assert refusal.value.__cause__.diag.constraint_name == "reports_gynecology_gate"
    assert archive(*saved) == saved
    assert not GynecologyRelease.objects.exists()
    with restore_release():
        issue_before_rescreen(screener, ready)
        with pytest.raises(DatabaseError, match="Refusing to unapply reports.0020"):
            migrate(PRIOR)
    assert GynecologyRelease.objects.get().screen_id == direct.pk
