"""Cytology screening stays separate from diagnosis wording and signing authority."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.tests.issued import correct_part
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import block, details, direct, screen
from cytology.tests.screen_helpers import checked_direct as checked_direct
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.checking import mark_ready_again, send_back
from histology.tests.test_staining_services import cut, done, recut, reject
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import grant_sign_out, sign
from reports.tests.conftest import lab as lab
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout import diagnosis
from signout.diagnosis import remove_diagnosis, review_evidence, save_diagnosis
from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.services import assign_case, take_case

pytestmark = pytest.mark.django_db

NOTE = "Private screening observation."
REVISED = "Corrected internal observation."
REASON = "Corrected the example entry."
DRAFT = "Example draft finding."
TYPED = "Entered while the case was open."
PANEL = b'aria-labelledby="cytology-screening-heading"'


def route(name, case, draft=None):
    args = [case.pk] if draft is None else [case.pk, draft.pk]
    return reverse(f"signout:{name}", args=args)


def screening_panel(response):
    """Read the actual status for this case, separate from the labels in Help."""
    assert PANEL in response.content
    return response.content.split(PANEL, 1)[1].split(b"</section>", 1)[0].decode()


@pytest.fixture
def author(pathologist, cyto_case):
    grant_sign_out(pathologist)
    take_case(actor=pathologist, case_id=cyto_case.pk, seen=None)
    return pathologist


@pytest.fixture
def screened(screener, cyto_case, checked_direct):
    return screen(screener, cyto_case, notes=NOTE)


def write(user, case, parts, evidence, **changes):
    return save_diagnosis(
        actor=user, case_id=case.pk, parts=parts, text=DRAFT, expected_review=evidence, **changes
    )


def new_draft(user, case, parts):
    return write(user, case, parts, review_evidence(user, case.pk))


def events():
    return AuditEvent.objects.filter(object_type="signout.diagnosis")


def accesses(user, case):
    return AccessRecord.objects.filter(
        account=user,
        kind=AccessKind.RECORD,
        capacity=AccessCapacity.LABORATORY,
        object_type="cases.case",
        object_id=str(case.pk),
    )


def test_taking_a_case_does_not_grant_drafting_and_other_workflows_keep_their_rules(
    client,
    pathologist,
    cyto_case,
    cyto_parts,
    case,
    screener,
    histotechnologist,
    he,
):
    actor = pathologist
    client.force_login(actor)
    for subject in (cyto_case, case):
        assert client.post(route("take-now", subject), {"seen": 0}).status_code == 302
    marked = client.get(route("case", cyto_case))
    assert marked.context["mine"] and not marked.context["can_draft"]
    assert b"Not grossed yet" not in marked.content
    assert b"this cytology case requires Can sign out cases" in marked.content
    assert route("diagnosis-new", cyto_case).encode() not in marked.content
    assert reverse("histology:slides", args=[cyto_case.pk]).encode() in marked.content
    assert client.get(route("diagnosis-new", cyto_case)).status_code == 302
    with pytest.raises(PermissionDenied):
        review_evidence(actor, cyto_case.pk)
    with pytest.raises(PermissionDenied):
        write(actor, cyto_case, cyto_parts, None)
    details(screener, cyto_parts[0])
    done(histotechnologist, cyto_case, direct(screener, cyto_parts[0], he))
    screen(screener, cyto_case, notes=NOTE)
    assert NOTE in screening_panel(client.get(route("case", cyto_case)))
    plain = client.get(route("case", case))
    assert plain.context["can_draft"] and b"Not grossed yet" in plain.content
    assert PANEL not in plain.content and plain.context["cytology_review"] is None
    assert NOTE.encode() not in plain.content and b"Synthetic observation." not in plain.content
    assert b'name="review"' not in client.get(route("diagnosis-new", case)).content
    assert write(actor, case, list(case.parts.all()), None).pk


@pytest.mark.parametrize(
    "role", ["admin", "supervisor", "cytotechnologist", "pathologists_assistant"]
)
def test_a_grant_without_direct_pathologist_role_cannot_write(
    role,
    make_user,
    cyto_case,
    cyto_parts,
    author,
    client,
):
    actor = grant_sign_out(make_user(f"role-{role}", role, is_superuser=True))
    saved = new_draft(author, cyto_case, cyto_parts)
    edit = review_evidence(author, cyto_case.pk, saved.pk)
    remove = review_evidence(author, cyto_case.pk, saved.pk, removing=True)
    client.force_login(actor)
    page = client.get(route("case", cyto_case))
    assert not page.context["can_draft"]
    assert client.get(route("diagnosis-remove", cyto_case, saved)).status_code == 403
    with pytest.raises(PermissionDenied):
        review_evidence(actor, cyto_case.pk)
    with pytest.raises(PermissionDenied):
        write(actor, cyto_case, cyto_parts, edit, diagnosis_id=saved.pk, expected_revision=1)
    with pytest.raises(PermissionDenied):
        remove_diagnosis(
            actor=actor,
            case_id=cyto_case.pk,
            diagnosis_id=saved.pk,
            expected_revision=1,
            expected_review=remove,
        )
    assert DiagnosisRevision.objects.count() == events().count() == 1


@pytest.mark.parametrize("loss", ["role", "grant"])
def test_the_assignee_still_needs_both_permissions_to_revise_or_remove(
    loss,
    client,
    author,
    cyto_case,
    cyto_parts,
):
    saved = new_draft(author, cyto_case, cyto_parts)
    client.force_login(author)
    edit = route("diagnosis-edit", cyto_case, saved)
    remove = route("diagnosis-remove", cyto_case, saved)
    opened = client.get(edit).context["form"].initial
    confirm = client.get(remove).context["form"].initial
    if loss == "role":
        author.groups.add(Group.objects.get_or_create(name="admin")[0])
        author.groups.remove(Group.objects.get(name="pathologist"))
    else:
        author.user_permissions.clear()
    assert client.get(edit).status_code == 302
    refused = client.post(edit, opened | {"text": TYPED})
    assert refused.context["no_submit"] and b'name="review"' not in refused.content
    assert client.post(remove, confirm).status_code == 403
    with pytest.raises(PermissionDenied):
        write(
            author,
            cyto_case,
            cyto_parts,
            opened["review"],
            diagnosis_id=saved.pk,
            expected_revision=1,
        )
    with pytest.raises(PermissionDenied):
        remove_diagnosis(
            actor=author,
            case_id=cyto_case.pk,
            diagnosis_id=saved.pk,
            expected_revision=1,
            expected_review=confirm["revision"].split(".")[1],
        )
    assert DiagnosisRevision.objects.count() == events().count() == 1


def test_draft_before_any_preparation_and_keep_concurrent_validation(
    client,
    author,
    cyto_case,
    cyto_parts,
    screener,
    he,
    patient,
):
    client.force_login(author)
    url = route("diagnosis-new", cyto_case)
    opened = client.get(url)
    assert opened.status_code == 200 and "no-store" in opened["Cache-Control"]
    assert b"Part A needs a direct preparation or cell block." in opened.content
    assert b"Not grossed yet" not in opened.content
    data = opened.context["form"].initial | {"parts": [row.pk for row in cyto_parts], "text": DRAFT}
    token = data["review"]
    assert len(token) == 64 and token != data["patient_context"]
    for invalid in (None, "x", token[:-1] + "!", data["patient_context"], [token, token]):
        submission = data.copy()
        if invalid is None:
            submission.pop("review")
        else:
            submission["review"] = invalid
        answer = client.post(url, submission)
        assert diagnosis.REVIEW_CHANGED in answer.context["form"].non_field_errors()
        assert not Diagnosis.objects.exists()
    with pytest.raises(ValidationError) as refused:
        write(author, cyto_case, cyto_parts, None)
    assert refused.value.code == "stale"
    direct(screener, cyto_parts[0], he)
    changed = client.post(url, data | {"text": "", "comment": TYPED})
    form = changed.context["form"]
    assert "text" in form.errors and diagnosis.REVIEW_CHANGED in form.non_field_errors()
    assert form["comment"].value() == TYPED and form["review"].value() != token
    assert b"Slide checks are still outstanding." in changed.content
    assert b"Record the part&#x27;s adequacy first." in changed.content
    assert b"Part B needs a direct preparation or cell block." in changed.content
    assert patient.family_name.encode() not in changed.content
    assert client.post(url, data | {"review": form["review"].value()}).status_code == 302
    assert DiagnosisRevision.objects.get().parts == "A, B"
    assert events().get().actor_id == author.pk
    assert (
        b"Check the case review for pending work."
        in client.get(route("preview", cyto_case)).content
    )


@pytest.mark.parametrize(
    ("role", "review", "drafts"),
    [
        ("cytotechnologist", True, False),
        ("pathologist", True, True),
        ("supervisor", True, True),
        ("pathologists_assistant", True, True),
        ("admin", True, True),
        ("billing", False, False),
        ("client_services", False, False),
        ("histotechnologist", False, False),
        ("portal", False, False),
    ],
)
def test_screening_and_drafts_have_separate_read_boundaries(
    role,
    review,
    drafts,
    make_user,
    clinic,
    patient,
    client,
    author,
    cyto_case,
    cyto_parts,
    screened,
):
    actor = make_user("reader", client=clinic) if role == "portal" else make_user("reader", role)
    new_draft(author, cyto_case, cyto_parts)
    client.force_login(actor)
    with CaptureQueriesContext(connection) as queries:
        page = client.get(route("case", cyto_case))
    if role == "portal":
        assert page.status_code == 403
    else:
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        assert not page.context["can_draft"]
    assert (NOTE.encode() in page.content) == review
    assert (PANEL in page.content) == review
    assert (DRAFT.encode() in page.content) == drafts
    assert patient.family_name.encode() not in page.content
    if not review:
        assert not any('"cytology_screening"."notes"' in query["sql"] for query in queries)
        assert not any('"cytology_partrecord"."adequacy"' in query["sql"] for query in queries)
    if review:
        panel = screening_panel(page)
        assert screened.recorder in panel
        instant = timezone.localtime(screened.recorded_at)
        assert f'<time datetime="{instant.isoformat()}">{instant:%Y-%m-%d %H:%M %Z}</time>' in panel
    preview = client.get(route("preview", cyto_case))
    assert preview.status_code == (200 if drafts else 403)
    assert NOTE.encode() not in preview.content
    logs = accesses(actor, cyto_case)
    assert logs.count() == int(role != "portal") + int(drafts)
    assert not logs.exclude(patient_at_read_id=patient.pk).exists()


def test_revisions_void_rejection_replacement_and_a_removed_draft_stay_in_history(
    client,
    author,
    cyto_case,
    cyto_parts,
    checked_direct,
    screened,
    screener,
    histotechnologist,
):
    case = cyto_case
    saved = new_draft(author, case, cyto_parts)
    client.force_login(author)
    url = route("diagnosis-edit", case, saved)
    remove = route("diagnosis-remove", case, saved)
    case_url = route("case", case)
    old = client.get(url)
    assert NOTE.encode() in old.content and NOTE not in str(old.context["form"].initial)
    claim = old.context["form"].initial | {"text": TYPED}
    fallback = client.get(remove)
    assert NOTE.encode() in fallback.content and "no-store" in fallback["Cache-Control"]
    logs = accesses(author, case)
    assert logs.count() == 2 and not logs.exclude(patient_at_read_id=case.patient_id).exists()
    confirmation = fallback.context["form"].initial
    assert confirmation["revision"] == client.get(case_url).context["removals"][0][1]
    screen(screener, case, action="correct", notes=REVISED, reason=REASON)
    changed = client.post(url, claim)
    assert REVISED.encode() in changed.content and NOTE.encode() not in changed.content
    assert REASON.encode() not in changed.content
    form = changed.context["form"]
    assert diagnosis.REVIEW_CHANGED in form.non_field_errors()
    assert form["text"].value() == TYPED
    assert client.post(remove, confirmation).status_code == 302
    assert DiagnosisRevision.objects.count() == 1
    assert client.post(url, claim | {"review": form["review"].value()}).status_code == 302
    screen(screener, case, action="void", reason=REASON)
    voided = client.get(case_url)
    assert "Screening voided" in screening_panel(voided)
    assert all(word.encode() not in voided.content for word in (NOTE, REVISED, REASON))
    screen(screener, case, notes=NOTE, reason=REASON)
    reject(histotechnologist, case, checked_direct)
    rejected = client.get(case_url)
    assert (
        b"A replacement slide is still due." in rejected.content
        and NOTE.encode() not in rejected.content
    )
    recut(histotechnologist, case, checked_direct)
    after = client.get(case_url)
    panel = screening_panel(after)
    assert "Replaced by A-2" in panel and "Screening pending" in panel
    assert NOTE.encode() not in after.content
    with pytest.raises(ValidationError) as wrong_action:
        remove_diagnosis(
            actor=author,
            case_id=case.pk,
            diagnosis_id=saved.pk,
            expected_revision=2,
            expected_review=review_evidence(author, case.pk, saved.pk),
        )
    assert wrong_action.value.code == "stale"
    confirmation = client.get(remove).context["form"].initial
    assert client.post(remove, confirmation).status_code == 302
    assert list(saved.revisions.order_by("number").values_list("text", "removed")) == [
        (DRAFT, False),
        (TYPED, False),
        (TYPED, True),
    ]
    assert not DiagnosisPart.objects.filter(released_at__isnull=True).exists()
    assert events().count() == 3 and not events().exclude(actor=author).exists()
    payload = str(list(events().values_list("before", "after", "reason")))
    assert all(word not in payload for word in (NOTE, REVISED, REASON))


def test_current_coverage_uses_only_remaining_parts_and_the_report_projection(
    client,
    author,
    cyto_case,
    cyto_parts,
    screened,
    screener,
    histotechnologist,
    reason,
    accessioner,
    patient,
    synthetic_pdf,
    lab,
):
    a, b = cyto_parts
    case = cyto_case
    details(screener, b, "Rejected example entry.")
    cell = block(screener, a)
    two = cut(histotechnologist, case, cell, count=2)
    done(histotechnologist, case, *two)
    screen(screener, case, "A1", notes=REVISED)
    ticket = raised(accessioner, case, reason, b)
    client.force_login(author)
    opened = client.get(route("diagnosis-new", case))
    assert b"Requisition hold" in opened.content
    decided(accessioner, ticket, "reject", reviewed_material=True)
    data = opened.context["form"].initial | {"text": DRAFT, "parts": [a.pk, b.pk]}
    rejected = client.post(route("diagnosis-new", case), data)
    assert b"Part B was rejected" in rejected.content
    assert b"Rejected example entry." not in rejected.content
    saved = new_draft(author, case, [a.pk])
    case_url = route("case", case)
    page = client.get(case_url)
    assert all(word.encode() in page.content for word in (NOTE, REVISED, "A1-1", "A1-2"))
    preview = client.get(route("preview", case))
    assert preview.status_code == 200
    for wording in (
        "Synthetic observation.",
        "Cytospin",
        "Cell block",
        "A1-1, A1-2",
        "Part rejected",
    ):
        assert wording.encode() in preview.content
    for private in (
        NOTE,
        REVISED,
        "Synthetic block.",
        "Rejected example entry.",
        patient.family_name,
        "Not grossed yet",
    ):
        assert private.encode() not in preview.content
    stale = review_evidence(author, case.pk, saved.pk, removing=True)
    issue = sign(author, case)
    closed = client.get(case_url)
    assert not closed.context["can_draft"] and not closed.context["removals"]
    assert issue.number.encode() in closed.content and NOTE.encode() in closed.content
    assert b"Draft history" in closed.content
    with pytest.raises(ValidationError) as refused:
        remove_diagnosis(
            actor=author,
            case_id=case.pk,
            diagnosis_id=saved.pk,
            expected_revision=1,
            expected_review=stale,
        )
    assert refused.value.code == "not_open"


@pytest.mark.parametrize(
    "change", ["source", "facts", "screening", "issue", "assignment", "handoff"]
)
def test_a_change_undone_still_requires_a_fresh_review(
    change,
    author,
    cyto_case,
    cyto_parts,
    screened,
    screener,
    accessioner,
    reason,
    supervisor,
    pathologist_two,
    he,
    histotechnologist,
    client,
):
    case = cyto_case
    a, b = cyto_parts
    details(screener, b)
    done(histotechnologist, case, direct(screener, b, he))
    screen(screener, case, "B-1")
    token = review_evidence(author, case.pk)
    if change == "source":
        for text in ("Second example source.", a.site_text):
            correct_part(
                actor=accessioner, case_id=case.pk, part_id=a.pk, site_text=text, reason=REASON
            )
    elif change == "facts":
        for text in ("Another example.", "Synthetic observation."):
            details(screener, a, text, REASON)
    elif change == "screening":
        for text in (REVISED, NOTE):
            screen(screener, case, action="correct", notes=text, reason=REASON)
    elif change == "issue":
        decided(accessioner, raised(accessioner, case, reason))
    elif change == "assignment":
        for worker in (pathologist_two, author):
            assign_case(
                actor=supervisor,
                case_id=case.pk,
                seen=case.assignments.latest("sequence").pk,
                pathologist=worker.pk,
                reason=REASON,
            )
    else:
        sent = send_back(actor=author, case_id=case.pk, reason=REASON, seen_handoffs=0)
        client.force_login(author)
        assert "Sent back to histology" in screening_panel(client.get(route("case", case)))
        mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=sent.pk)
    with pytest.raises(ValidationError) as error:
        write(author, case, cyto_parts, token)
    assert error.value.code == "stale" and not events().exists()
    if change in ("source", "facts"):
        client.force_login(author)
        page = client.get(route("case", case))
        assert (
            "Screening out of date" in screening_panel(page) and NOTE.encode() not in page.content
        )
    assert new_draft(author, case, cyto_parts).pk


def test_a_move_back_stops_editor_replay_and_direct_writes(
    author,
    cyto_case,
    cyto_parts,
    screened,
    supervisor,
    other_patient,
    patient,
    client,
):
    client.force_login(author)
    saved = new_draft(author, cyto_case, cyto_parts)
    url = route("diagnosis-edit", cyto_case, saved)
    opened = client.get(url).context["form"].initial
    removal = review_evidence(author, cyto_case.pk, saved.pk, removing=True)
    move(supervisor, cyto_case.pk, other_patient)
    move(supervisor, cyto_case.pk, patient)
    response = client.post(url, opened | {"text": TYPED})
    assert response.status_code == 409 and b"data-vr-form-input-cleared" in response.content
    assert all(
        value.encode() not in response.content
        for value in (NOTE, DRAFT, TYPED, patient.family_name)
    )
    with pytest.raises(ValidationError) as error:
        remove_diagnosis(
            actor=author,
            case_id=cyto_case.pk,
            diagnosis_id=saved.pk,
            expected_revision=1,
            expected_review=removal,
        )
    assert error.value.code == "stale" and DiagnosisRevision.objects.count() == 1
    assert NOTE.encode() not in client.get(url).content


def test_screening_count_and_draft_count_do_not_change_page_queries(
    author,
    cyto_case,
    cyto_parts,
    screened,
    screener,
    he,
    histotechnologist,
    client,
):
    case = cyto_case
    client.force_login(author)
    saved = new_draft(author, case, [cyto_parts[0]])
    urls = (route("case", case), route("diagnosis-edit", case, saved), route("preview", case))

    def measure():
        counts = []
        for url in urls:
            with CaptureQueriesContext(connection) as captured:
                page = client.get(url)
                assert page.status_code == 200
            counts.append(len(captured))
        return counts

    measure()
    before = measure()
    new_draft(author, case, [cyto_parts[1]])
    for number in range(2, 8):
        slide = direct(screener, cyto_parts[0], he)
        done(histotechnologist, case, slide)
        screen(screener, case, f"A-{number}", notes=NOTE)
    assert measure() == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["correct", "grant", "rollback"])
def test_a_waiting_writer_rechecks_the_committed_screening_and_grant(
    change,
    author,
    cyto_case,
    cyto_parts,
    screened,
    screener,
):
    saved = new_draft(author, cyto_case, cyto_parts)
    action = partial(
        remove_diagnosis,
        actor=author,
        case_id=cyto_case.pk,
        diagnosis_id=saved.pk,
        expected_revision=1,
        expected_review=review_evidence(author, cyto_case.pk, saved.pk, removing=True),
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "grant":
                author.user_permissions.clear()
            else:
                screen(screener, cyto_case, action="correct", notes=REVISED, reason=REASON)
            pid, future = submit(pool, action)
            wait_for_block(pid, backend_pid(), future)
            if change == "rollback":
                transaction.set_rollback(True)
        if change == "rollback":
            assert future.result(timeout=WAIT).removed_at is not None
            assert DiagnosisRevision.objects.count() == events().count() == 2
        else:
            with pytest.raises(PermissionDenied if change == "grant" else ValidationError):
                future.result(timeout=WAIT)
            assert DiagnosisRevision.objects.count() == events().count() == 1
            assert saved.links.filter(released_at__isnull=True).count() == len(cyto_parts)
