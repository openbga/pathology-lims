"""Signed corrections to synthetic laboratory choices, independent of the R1 route."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd, KeptDraft
from accounts.roles import PATIENT_CAPABILITY, SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from cases.models import MAX_PARTS, designator_for
from clients.tests.test_portal_cases import pdf
from clients.tests.test_portal_cases import portal as portal
from clients.tests.test_portal_cases import reader as reader
from clinical.tests.upgrades import before_clinical_results
from core.models import AuditEvent, SignOff
from core.signoffs import intact, name_of
from cytology.models import GynecologyScreen, GynecologyScreenSlide
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, grant, ready_case, revise, screen
from cytology.tests.rescreen_helpers import complete_review
from histology.tests.helpers import accession_case
from jobs.models import Notice
from reports import amendment_fields, amendments, content, gynecology, services
from reports.amendment_fields import BAD_SELECTION, FINDING_CHANGED
from reports.dashboard import MY_AMENDMENTS
from reports.models import (
    AmendmentDraft,
    AmendmentRevision,
    GynecologyRelease,
    ReportFile,
    ReportVersion,
)
from reports.selectors import version_content, version_pdf
from reports.tests import test_amendment_staff as page
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import part_ids, sign, signed_in
from reports.tests.gynecology_helpers import (
    before_intraoperative,
    before_remote_sites,
    issue,
    issue_before_rescreen,
    supervise,
)
from reports.tests.test_addendum_database import raw_addendum
from reports.tests.test_addendum_database import raw_document as added
from reports.tests.test_amendment_database import raw_document, raw_issue
from reports.tests.test_amendment_document import poppler
from reports.tests.test_amendment_queues import assert_no_documents, figure
from reports.tests.test_amendment_release import opening, review
from reports.tests.test_cytology_database import changed
from reports.tests.test_database import at_commit, guard, insert_file, run
from reports.tests.test_gynecology_gates import local_type as local_type
from reports.tests.test_pages import no_patient_value, version_url
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from reports.tests.test_review_round1_storage import applied, archive, migrate, restore_release
from signout.diagnosis import save_diagnosis
from signout.services import assign_case, take_case
from signout.tests.conftest import gross_all

pytestmark = pytest.mark.django_db
INTERPRETATION = "gynecology:interpretation"
FIRST = "gynecology:adequacy:A"
SECOND = "gynecology:adequacy:B"
WHY = "Correct the example findings."
MIGRATION = "0021_gynecology_amendments"


@pytest.fixture
def examined(accessioner, accession_args, screener, histotechnologist, he, lab, supervisor):
    case = ready_case(accessioner, accession_args, screener, histotechnologist, he)
    screen(screener, case, *choices(supervisor))
    return case


@pytest.fixture
def direct(examined, screener, supervisor, make_user):
    grant(supervisor, screener)
    complete_review(make_user, examined)
    return issue(screener, examined)


@pytest.fixture
def replacements(supervisor):
    return choices(supervisor, suffix="TWO", is_negative=False, allow_release=False)


def both(replacements):
    interpretation, adequacy = replacements
    return {INTERPRETATION: str(interpretation.pk), SECOND: str(adequacy.pk)}


@pytest.mark.parametrize("size", [1, 40, MAX_PARTS - 1])
def test_each_choice_list_is_read_once_and_only_retained_parts_have_controls(
    size, supervisor, replacements, django_assert_max_num_queries
):
    interpretation, adequacy = choices(supervisor)
    letters = [designator_for(index) for index in range(1, size + 1)]
    section = {
        "interpretation": gynecology.choice(interpretation),
        "parts": [
            {"designator": letter, "adequacy": gynecology.choice(adequacy)} for letter in letters
        ],
    }
    source = {
        "case": {},
        "patient": {"identifier": None},
        "gynecology": section,
        "diagnoses": gynecology.diagnoses(section),
        "parts": [
            *({"designator": letter} for letter in letters),
            {"designator": "ZZ", "rejected": True},
        ],
    }
    with django_assert_max_num_queries(2):
        fields = amendment_fields.fields(source, identity=False, supervise=True)
    selected = {f"gynecology:adequacy:{letter}": str(replacements[1].pk) for letter in letters}
    assert [field.key for field in fields if field.finding] == [INTERPRETATION, *selected]
    with django_assert_max_num_queries(2):
        corrected, proposed, labels = amendment_fields.correction(source, selected)
    assert proposed == selected and labels == [f"Adequacy ({letter})" for letter in letters]
    assert corrected["parts"][-1] == source["parts"][-1]


@pytest.mark.parametrize("route", ["direct", "confirmation"])
def test_replacements_keep_the_screen_and_r1_review_on_every_issue_and_portal_pdf(
    route,
    portal,
    reader,
    renderer,
    examined,
    screener,
    supervisor,
    signer,
    viewer_signer,
    replacements,
    make_user,
):
    case = examined
    complete_review(make_user, case)
    supervise(signer)
    if route == "direct":
        grant(supervisor, screener)
        first = issue(screener, case)
    else:
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        first = issue(signer, case)
    original = version_content(viewer_signer, first.number)
    original_pdf = version_pdf(viewer_signer, first.number)
    baseline = archive(GynecologyRelease, GynecologyScreen, GynecologyScreenSlide)
    original_review = original["gynecology"]
    assert original_review["route"] == route
    second = addendum(viewer_signer, case, first)
    earlier = version_content(viewer_signer, second.number)
    third = amendment(
        signer,
        case,
        first,
        reason=WHY,
        values=[("site:A", "Another example source"), *reversed(both(replacements).items())],
    )
    body = version_content(viewer_signer, third.number)
    assert body["amendment"]["changes"] == ["Interpretation", "Adequacy (B)", "Site (A)"]
    assert body["amendment"]["reason"] == WHY
    revised = body["gynecology"]
    stamp = {
        "corrected_in": third.number,
        "recorder": name_of(signer),
        "recorded_at": content.iso_instant(third.signed_at),
    }
    interpretation, adequacy = replacements
    a, b = original_review["parts"]
    assert revised == {
        **original_review,
        "interpretation": gynecology.choice(interpretation) | stamp,
        "parts": [a, b | {"adequacy": gynecology.choice(adequacy) | stamp}],
    }
    assert body["diagnoses"] == gynecology.diagnoses(revised)
    assert body["diagnoses"][0]["diagnosis"] == interpretation.wording
    # An ordinary signer can still replace the older supplement after retirement.
    revise(supervisor, interpretation, is_active=False)
    revise(supervisor, adequacy, wording="New unused setting")
    fourth = amendment(viewer_signer, case, second, values=[("site:B", "Revised site")])
    other = version_content(viewer_signer, fourth.number)
    assert other["amendment"]["source"] == third.number
    assert other["amendment"]["preserved"]["signature"] == earlier["signature"]
    assert other["amendment"]["preserved"]["text"] == earlier["addition"]["text"]
    fifth = addendum(viewer_signer, case, fourth)
    for version in (third, fourth, fifth):
        frozen = version_content(viewer_signer, version.number)
        assert frozen["gynecology"] == revised
        assert frozen["diagnoses"] == body["diagnoses"]
        downloaded = portal.get(pdf(version))
        assert downloaded.status_code == 200 and "no-store" in downloaded["Cache-Control"]
        assert downloaded.content == version_pdf(viewer_signer, version.number)[1]
        printed = " ".join(poppler(downloaded.content, "-layout").decode().split())
        for value in (interpretation.wording, adequacy.wording):
            assert printed.count(value) == 1
        assert first.number in printed and third.number in printed
        assert original_review["interpretation"]["wording"] not in printed
        assert "New unused setting" not in printed
        assert name_of(screener) in printed and name_of(signer) in printed
    assert archive(*baseline) == baseline
    assert version_content(viewer_signer, first.number) == original
    assert version_pdf(viewer_signer, first.number) == original_pdf
    assert portal.get(pdf(first)).content == original_pdf[1]
    assert all(intact(v.signoff) for v in ReportVersion.objects.select_related("signoff"))
    for version in (third, fourth):
        notice = Notice.objects.get(recipient=reader, object_id=version.pk)
        assert notice.reference == case.number and notice.data == {}
    events = AuditEvent.objects.filter(object_type__startswith="reports.").values()
    for private in (WHY, interpretation.wording, adequacy.wording):
        assert private not in str((list(events), list(Notice.objects.values())))


def test_only_an_explicit_supervisor_can_replace_a_choice(
    synthetic_pdf, direct, examined, signer, supervisor, screener, replacements, client
):
    selected = both(replacements)
    client.force_login(signer)
    url = page.address(direct)
    assert client.post(url, page.opening()).url == url
    editor = client.get(url)
    form = editor.context["form"]
    assert "Can supervise cytology" in editor.content.decode()
    assert "Gynecologic findings" not in form.sections
    assert "Diagnoses and comments" not in form.sections
    refused = client.post(url, page.entries(direct, **selected))
    assert BAD_SELECTION in refused.content.decode()
    for user in (signer, supervise(supervisor), supervise(screener)):
        with pytest.raises(PermissionDenied):
            saved(user, examined, direct, values=list(selected.items()))
    row = AmendmentRevision.objects.values().get()
    del row["id"]
    row.update(revision=2, amendment_values=selected, changes=["Interpretation", "Adequacy (B)"])
    with pytest.raises(IntegrityError, match="cytology supervision"), transaction.atomic():
        AmendmentRevision.objects.create(**row)
    assert AmendmentRevision.objects.count() == 1
    assert amendment(signer, examined, direct).sequence == 2


@pytest.mark.parametrize("grant", [SUPERVISE_CYTOLOGY_CAPABILITY, SIGN_OUT_CAPABILITY])
def test_loss_of_a_grant_blocks_saving_over_a_result_review_and_signature(
    grant, synthetic_pdf, direct, examined, signer, replacements, monkeypatch
):
    supervise(signer)
    head = saved(signer, examined, direct, values=list(both(replacements).items()))
    seen = review(signer, examined, direct).seen
    valid = raw_document(head, signer, head.saved_at)
    permission = signer.user_permissions.get(codename=grant)
    CapabilityEnd.objects.create(
        user=signer, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        review(signer, examined, direct)
    with pytest.raises(PermissionDenied):
        amendments.save_amendment(
            **opening(signer, examined, direct),
            expected_revision=head.revision,
            source_id=direct.pk,
            values=[("site:A", "Unrelated site")],
        )
    with monkeypatch.context() as patch:
        patch.setattr(services, "_confirm_signer", lambda *a, **kw: pytest.fail("No factors"))
        with pytest.raises(PermissionDenied):
            amendment(signer, examined, direct, seen=seen)
    with pytest.raises(IntegrityError), transaction.atomic():
        raw_issue(head, signer, document=valid)
    row = AmendmentRevision.objects.values().get(pk=head.pk)
    del row["id"]
    row.update(revision=3, amendment_values={"site:A": "Unrelated site"}, changes=["Site (A)"])
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentRevision.objects.create(**row)
    assert AmendmentRevision.objects.count() == 2 and ReportVersion.objects.count() == 1
    team = Group.objects.create(name="Example supervised signers")
    team.permissions.add(permission)
    signer.groups.add(team)
    renewed = review(signer, examined, direct)
    assert amendment(signer, examined, direct, seen=renewed.seen).sequence == 2


@pytest.mark.parametrize("patient_grant", [False, True])
def test_supervision_controls_only_pending_finding_corrections_on_queues_and_version_pages(
    patient_grant,
    client,
    synthetic_pdf,
    examined,
    direct,
    signer,
    viewer_signer,
    replacements,
    identified,
):
    author = supervise(viewer_signer if patient_grant else signer)
    alternate = addendum(author, examined, direct)
    findings = [(SECOND, str(replacements[1].pk))]
    private_reason = "Synthetic finding correction reason."
    private_site = "Synthetic corrected site."
    saved(author, examined, direct, values=findings, reason=private_reason)
    saved(author, examined, alternate, values=findings, reason=private_reason)
    saved(author, examined, alternate, values=[("site:A", private_site)])
    client.force_login(author)

    def check(*expected):
        with CaptureQueriesContext(connection) as queries:
            dashboard = figure(client, MY_AMENDMENTS)
            assert dashboard["url"] == reverse("reports:amendment_worklist")
            worklist = client.get(dashboard["url"])
        assert "Can supervise cytology" in dashboard["definition"]
        assert b"appears here only while you hold Can supervise cytology." in worklist.content
        assert_no_documents(queries)
        rows = worklist.context["page_obj"]
        assert rows.paginator.count == dashboard["count"] == len(expected)
        assert [row["number"] for row in rows] == [target.number for target in expected]
        assert all(
            set(row) == {"opened_at", "number", "priority_name", "demonstration"} for row in rows
        )
        body = worklist.content.decode()
        assert no_patient_value(body)
        assert private_reason not in body and private_site not in body
        for choice in replacements:
            assert choice.wording not in body
        for target in (direct, alternate):
            editor = page.address(target)
            action = f'href="{editor}"'
            assert (action in body) == (target in expected)
            version = client.get(version_url(target.number))
            assert version.status_code == 200
            assert (action in version.content.decode()) == (target in expected)
            assert client.get(editor).status_code == (200 if target in expected else 403)

    check(direct, alternate)
    permission = author.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=author, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    check(alternate)
    team = Group.objects.create(name="Example returning supervisors")
    team.permissions.add(permission)
    author.groups.add(team)
    check(direct, alternate)


def test_the_editor_keeps_other_edits_and_requires_a_new_review_after_a_choice_edit(
    synthetic_pdf, client, direct, examined, signer, supervisor, replacements, identified
):
    client.force_login(supervise(signer))
    url = page.address(direct)
    assert client.post(url, page.opening(reason=WHY)).url == url
    editor = client.get(url)
    form = editor.context["form"]
    assert list(form.sections) == ["Gynecologic findings", "Part sites", "Accession details"]
    interpretation, adequacy = replacements
    for key, revision in ((INTERPRETATION, interpretation), (FIRST, adequacy), (SECOND, adequacy)):
        assert str(revision.pk) in dict(form.fields[key].choices)
        assert not form[key].value() and f"clear_{key}" not in form.fields
    selected = both(replacements) | {"site:B": "Changed example site", "reason": WHY}
    missing = client.post(url, page.entries(direct, **(selected | {"reason": ""})))
    assert missing.context["form"].has_error("reason", "required")
    assert missing.context["form"][SECOND].value() == selected[SECOND]
    assert client.post(url, page.entries(direct, **selected)).url == url
    preview = page.review(client, direct, **selected)
    page.reads(preview, signer, examined, direct, draft=AmendmentDraft.objects.get())
    assert [label for label, _ in preview.context["changes"]] == [
        "Interpretation",
        "Adequacy (B)",
        "Site (B)",
    ]
    for revision in replacements:
        assert preview.content.decode().count(revision.wording) == 1
    assert identified.family_name not in preview.content.decode()
    assert not KeptDraft.objects.exists()
    revised = revise(supervisor, replacements[0], wording="New local interpretation")
    refused = page.confirm(client, direct, page.evidence(preview))
    assert "Gynecologic choices changed" in refused.content.decode()
    assert not refused.context["can_review"]
    assert b'name="step" value="preview"' not in refused.content
    form = refused.context["form"]
    assert form[INTERPRETATION].value() == ""
    assert form[SECOND].value() == selected[SECOND]
    assert form["site:B"].value() == selected["site:B"]
    retry = page.entries(direct, revision=2, **selected)
    assert client.post(url, retry).context["form"].has_error(INTERPRETATION, "invalid_choice")
    retry[INTERPRETATION] = ""
    assert client.post(url, retry).context["form"].has_error(INTERPRETATION, "required")
    selected[INTERPRETATION] = str(revised.pk)
    assert client.post(url, page.entries(direct, revision=2, **selected)).url == url
    current = page.review(client, direct, revision=3, **selected)
    assert revised.wording in current.content.decode()
    assert page.confirm(client, direct, page.evidence(current), revision=3).status_code == 302
    assert ReportVersion.objects.count() == 2


def test_mixed_identity_and_choice_edits_keep_both_grants(
    synthetic_pdf, direct, examined, signer, viewer_signer, replacements
):
    values = [(FIRST, str(replacements[1].pk)), ("family_name", page.NEW_NAME)]
    with pytest.raises(PermissionDenied):
        saved(supervise(signer), examined, direct, values=values)
    author = supervise(viewer_signer)
    head = saved(author, examined, direct, values=values)
    with signed_in(author):
        shown = review(author, examined, direct)
        assert shown.has_identity and shown.changes == ("Adequacy (A)", "Family name")
    permission = author.user_permissions.get(codename=PATIENT_CAPABILITY)
    author.user_permissions.remove(permission)
    with pytest.raises(PermissionDenied):
        amendment(author, examined, direct, seen=shown.seen)
    assert head.draft.revisions.count() == 2 and ReportVersion.objects.count() == 1
    author.user_permissions.add(permission)
    with signed_in(author):
        fresh = review(author, examined, direct)
    released = amendment(author, examined, direct, seen=fresh.seen)
    result = version_content(author, released.number)
    assert result["patient"]["family_name"] == page.NEW_NAME
    assert result["gynecology"]["parts"][0]["adequacy"]["corrected_in"] == released.number
    assert (
        result["gynecology"]["interpretation"]
        == version_content(author, direct.number)["gynecology"]["interpretation"]
    )


def test_independent_result_corrections_retain_the_other_fields_earlier_credit(
    synthetic_pdf, direct, examined, signer, viewer_signer, supervisor, replacements
):
    interpretation, adequacy = replacements
    second = amendment(
        supervise(signer), examined, direct, values=[(INTERPRETATION, str(interpretation.pk))]
    )
    previous = version_content(viewer_signer, second.number)
    revised = revise(supervisor, adequacy, wording="Updated local example wording")
    third = amendment(
        supervise(viewer_signer),
        examined,
        second,
        values=[(FIRST, str(revised.pk)), (SECOND, str(revised.pk))],
    )
    body = version_content(viewer_signer, third.number)
    assert body["amendment"]["changes"] == ["Adequacy (A)", "Adequacy (B)"]
    assert body["diagnoses"] == previous["diagnoses"]
    assert body["gynecology"]["interpretation"] == previous["gynecology"]["interpretation"]
    assert body["gynecology"]["interpretation"]["corrected_in"] == second.number
    for part in body["gynecology"]["parts"]:
        assert part["adequacy"]["wording"] == revised.wording
        assert part["adequacy"]["corrected_in"] == third.number
        assert part["adequacy"]["recorder"] == name_of(viewer_signer)


def test_revision_selectors_lists_and_order_are_checked_on_save_and_in_storage(
    synthetic_pdf, direct, examined, signer, supervisor, replacements
):
    supervise(signer)
    old = GynecologyScreen.objects.get()
    earlier = revise(supervisor, old.interpretation, position=5)
    selected = both(replacements)
    head = saved(signer, examined, direct, values=list(selected.items()))
    row = AmendmentRevision.objects.values().get(pk=head.pk)
    del row["id"]
    row.update(revision=3, reason=WHY)
    invalid = [
        ("diagnosis:A,B", "Not a list choice", "Diagnosis (A, B)"),
        ("comment:A,B", "Not a list choice", "Comment (A, B)"),
        ("adequacy:A", "Free entry", "Adequacy (A)"),
        ("gynecology:adequacy:C", selected[SECOND], "Adequacy (C)"),
        ("gynecology:adequacy:0", selected[SECOND], "Adequacy (A)"),
        (INTERPRETATION, str(earlier.pk), "Interpretation"),
        (INTERPRETATION, selected[SECOND], "Interpretation"),
        (FIRST, selected[INTERPRETATION], "Adequacy (A)"),
        (FIRST, str(old.adequacies[str(examined.parts.get(designator="A").pk)]), "Adequacy (A)"),
    ]
    for invalid_id in (
        None,
        True,
        replacements[0].pk,
        "0" + selected[INTERPRETATION],
        str(2**63),
        "1.0",
        "",
        " 1",
        "unknown",
    ):
        invalid.append((INTERPRETATION, invalid_id, "Interpretation"))
    for key, value, label in invalid:
        with pytest.raises(ValidationError):
            saved(signer, examined, direct, reason=WHY, values=[(key, value)])
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(
                **(row | {"amendment_values": {key: value}, "changes": [label]})
            )
    for labels in ([], ["Interpretation"], ["Adequacy (B)", "Interpretation"]):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**(row | {"changes": labels}))
    assert head.draft.revisions.count() == 2
    with (
        pytest.raises(DatabaseError, match="Refusing to unapply reports.0021"),
        transaction.atomic(),
    ):
        run(guard("reports", MIGRATION))


def test_a_raw_issue_must_match_the_choices_roster_generated_diagnosis_and_stamps(
    synthetic_pdf, direct, examined, signer, replacements
):
    supervise(signer)
    head = saved(signer, examined, direct, values=list(both(replacements).items()))
    valid = raw_document(head, signer, head.saved_at)
    result = ("gynecology", "interpretation")
    part = ("gynecology", "parts", 1)
    for path, value in (
        ((*result, "revision_id"), float(replacements[0].pk)),
        ((*result, "sequence"), 1.0),
        ((*result, "choice_id"), replacements[1].choice_id),
        ((*result, "is_negative"), True),
        ((*result, "corrected_in"), direct.number),
        ((*part, "adequacy", "recorder"), "Different signer"),
        (
            (*part, "adequacy", "recorded_at"),
            content.iso_instant(head.saved_at - timedelta(seconds=1)),
        ),
        ((*part, "slides", 0, "revision"), 99),
        (("gynecology", "parts", 0, "adequacy"), gynecology.choice(replacements[1])),
        (("gynecology", "screener", "name"), "Changed"),
        (("gynecology", "review", "signer", "id"), signer.pk),
        (("gynecology", "route"), "confirmation"),
        (("diagnoses", 0, "diagnosis"), "Invented wording"),
        (("diagnoses", 0, "parts"), ["B"]),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(head, signer, document=changed(valid, path, value))
    original = head.draft.target
    addition = added(original, signer)
    addition["gynecology"] = valid["gynecology"]
    addition["diagnoses"] = valid["diagnoses"]
    with pytest.raises(IntegrityError), transaction.atomic():
        raw_addendum(original, signer, document=addition)
    key = raw_issue(head, signer, document=valid)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).replaces_id == direct.pk


@pytest.mark.parametrize("change", ["retired", "undone", "reordered"])
def test_a_changed_selection_cannot_be_reused_even_after_undo(
    change, synthetic_pdf, direct, examined, signer, replacements, supervisor
):
    supervise(signer)
    selected = [(FIRST, str(replacements[1].pk))]
    head = saved(signer, examined, direct, values=selected)
    valid = raw_document(head, signer, head.saved_at)
    seen = review(signer, examined, direct).seen
    if change == "retired":
        revise(supervisor, replacements[1], is_active=False)
    elif change == "reordered":
        revise(supervisor, replacements[1], position=6)
    else:
        edited = revise(supervisor, replacements[1], wording="A temporary example")
        revise(supervisor, edited, wording=replacements[1].wording)
    with pytest.raises(ValidationError, match=FINDING_CHANGED):
        review(signer, examined, direct)
    with pytest.raises(ValidationError) as refused:
        amendment(signer, examined, direct, seen=seen)
    assert refused.value.code == "changed"
    with pytest.raises(ValidationError):
        saved(signer, examined, direct, reason=WHY, values=selected)
    with pytest.raises(IntegrityError), transaction.atomic():
        raw_issue(head, signer, document=valid)
    row = AmendmentRevision.objects.values().get(pk=head.pk)
    del row["id"]
    row.update(revision=3, reason=WHY)
    with pytest.raises(IntegrityError, match="current gynecologic result"), transaction.atomic():
        AmendmentRevision.objects.create(**row)
    assert head.draft.revisions.count() == 2 and ReportVersion.objects.count() == 1
    assert amendment(signer, examined, direct, values=[("site:B", "Corrected site")]).sequence == 2


@pytest.mark.django_db(transaction=True)
def test_signing_waits_for_a_catalog_change_then_refuses_the_old_selection(
    synthetic_pdf,
    direct,
    examined,
    signer,
    replacements,
    supervisor,
):
    supervise(signer)
    saved(signer, examined, direct, values=list(both(replacements).items()))
    seen = review(signer, examined, direct).seen
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            revise(supervisor, replacements[1], is_active=False)
            pid, waiting = submit(pool, lambda: amendment(signer, examined, direct, seen=seen))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError) as refused:
            waiting.result(timeout=WAIT)
    assert refused.value.code == "changed"
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )
    assert not AuditEvent.objects.filter(action=services.AMENDMENT_ACTION).exists()


@pytest.mark.django_db(transaction=True)
def test_an_earlier_case_of_the_same_type_keeps_its_ordinary_amendment_through_upgrade(
    accessioner, accession_args, local_type, assistant, signer, lab, viewer_signer, synthetic_pdf
):
    args = accession_args(case_type=local_type)
    with restore_release():
        migrate(("cytology", "0003_screening"))
        legacy = accession_case(actor=accessioner, **args)
        # Restore the material and custody rules for today's case reader only
        # after accession, while keeping the original report and amendment schema.
        migrate(("reports", "0019_gynecology_gates"), ("consultations", "0004_returns"))
        assert ("reports", "0020_gynecology_release") not in applied()
        with before_clinical_results():
            gross_all(assistant, legacy)
            take_case(actor=signer, case_id=legacy.pk, seen=None)
        with before_remote_sites():
            with before_intraoperative(legacy):
                save_diagnosis(
                    actor=signer, case_id=legacy.pk, parts=part_ids(legacy), text="Example."
                )
                first = sign(signer, legacy)
                second = amendment(
                    signer, legacy, first, values=[("diagnosis:A", "Revised example.")]
                )
            records = archive(ReportVersion, ReportFile, AmendmentRevision, SignOff)
            migrate(("reports", MIGRATION))
            assert archive(*records) == records
    third = amendment(signer, legacy, second, values=[("comment:A", "Updated comment.")])
    body = version_content(viewer_signer, third.number)
    assert "gynecology" not in body
    assert body["diagnoses"][0]["diagnosis"] == "Revised example."
    assert body["diagnoses"][0]["comment"] == "Updated comment."


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_signed_shared_fields_and_guards_later_drafts(
    synthetic_pdf,
    screener,
    supervisor,
    examined,
    signer,
    replacements,
):
    key = ("reports", MIGRATION)
    prior = ("reports", "0020_gynecology_release")
    latest = applied()
    grant(supervisor, screener)
    with restore_release():
        direct, old_link = issue_before_rescreen(screener, examined)
        with before_remote_sites():
            original = archive(ReportVersion, old_link, ReportFile, SignOff)
            migrate(prior)
            assert key not in applied() and archive(*original) == original
            predicate = "reports_amendment_has_gynecology_findings"
            with connection.cursor() as cursor:
                cursor.execute("SELECT to_regprocedure(%s)", [f"{predicate}(bigint)"])
                assert cursor.fetchone() == (None,)
            with before_intraoperative(examined):
                second = amendment(signer, examined, direct)
            ordinary = AmendmentRevision.objects.order_by("-revision").first()
            records = archive(*original, AmendmentRevision)
            migrate(key)
            assert archive(*records) == records
            with before_intraoperative(examined):
                findings = saved(
                    supervise(signer), examined, second, values=list(both(replacements).items())
                )
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT reports_amendment_has_gynecology_findings(%s), "
                    "reports_amendment_has_gynecology_findings(%s)",
                    [ordinary.pk, findings.pk],
                )
                assert cursor.fetchone() == (False, True)
            with pytest.raises(DatabaseError, match="Refusing to unapply reports.0021"):
                migrate(prior)
            assert key in applied()
    assert latest == applied()
    third = amendment(signer, examined, second, seen=review(signer, examined, second).seen)
    assert third.sequence == 3
