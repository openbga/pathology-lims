# ruff: noqa: F811 - pytest resolves the imported fixtures by name.
"""The evidence a correction page carries (cases.corrections.issue) and the one reading it is drawn
from: bound to the operator and the record, refused when older than its age limit, and a part's
label and revision always of one version. The independent review's reproductions (CC-23, CC-24),
adopted: they call the services through cases.tests.issued, which issues the evidence a page drawn
then would carry. Synthetic data only."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from django.core import signing
from django.db import connection, connections
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases import views
from cases.models import Case, CaseCorrection
from cases.services import accession_case
from cases.tests import issued
from cases.tests.test_correction_pages import case, details  # noqa: F401 - fixtures
from cases.tests.test_forms_write_only_what_was_reviewed import hidden
from cases.tests.test_rendered_forms_across_staff_actions import controls
from core.models import AccessKind, AccessRecord, RevealConfirmationRule

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("surface", ["correct", "correct-part", "cancel"])
def test_issued_form_is_bound_to_the_operator_and_record(surface, case, make_user, client):
    ids = [case.pk, case.parts.get().pk] if surface == "correct-part" else [case.pk]
    url = reverse("cases:" + surface, args=ids)
    actors = [make_user("binding-one", "supervisor"), make_user("binding-two", "supervisor")]
    forms = []
    # Issue both forms during the same second so the timestamp alone never distinguishes them.
    with patch.object(
        signing.TimestampSigner,
        "timestamp",
        return_value=signing.b62_encode(int(timezone.now().timestamp())),
    ):
        for user in actors:
            client.force_login(user)
            response = client.get(url)
            assert response.status_code == 200
            forms.append(hidden(response))
    issued = [f.get("shown") for f in forms]
    assert all(issued) and issued[0] != issued[1], (
        "Fresh pages did not carry evidence specific to each operator."
    )


@pytest.mark.parametrize("surface", ["correct", "correct-part"])
def test_existing_form_beyond_its_signed_lifetime_requires_review(
    client, case, accessioner, surface
):
    from cases.tests.test_correction_pages import part_details

    client.force_login(accessioner)
    if surface == "correct":
        url = reverse("cases:correct", args=[case.pk])
        data = details(case, submitter_reference="UPDATED-AFTER-SHIFT")
    else:
        part = case.parts.get()
        url = reverse("cases:correct-part", args=[case.pk, part.pk])
        data = part_details(part, containers=part.containers + 1)
    original = views._shown_token
    issued_at = int((timezone.now() - timedelta(seconds=views.SHOWN_MAX_AGE + 60)).timestamp())

    def draw_earlier(*args, **kwargs):
        with patch.object(
            signing.TimestampSigner, "timestamp", return_value=signing.b62_encode(issued_at)
        ):
            return original(*args, **kwargs)

    with patch.object(views, "_shown_token", draw_earlier):
        opened = client.get(url)
    claims = hidden(opened)
    with pytest.raises(signing.SignatureExpired):
        signing.loads(claims["shown"], salt=views.SHOWN_SALT, max_age=views.SHOWN_MAX_AGE)
    response = client.post(url, {**data, **claims})
    assert not CaseCorrection.objects.filter(case=case).exists(), (
        "The expired, unchanged form still committed."
    )
    assert response.status_code == 200


@pytest.mark.django_db(transaction=True)
def test_drawn_part_label_and_revision_come_from_one_reading(
    client, case, viewer_accessioner, supervisor, monkeypatch
):
    part = case.parts.get()
    old_label = part.container_label
    new_label = "Invented second container label"
    client.force_login(viewer_accessioner)
    before = part.revision
    original = views._part_row

    def write():
        try:
            issued.correct_part(
                actor=supervisor,
                case_id=case.pk,
                part_id=part.pk,
                expected_revision=before,
                expected_patient=case.patient_id,
                expected_case_revision=case.revision,
                reason="Rechecked at intake.",
                container_label=new_label,
                containers=part.containers + 1,
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:

        def during_read(*args):
            row = original(*args)
            pool.submit(write).result(timeout=15)
            return row

        monkeypatch.setattr(views, "_part_row", during_read)
        response = client.get(reverse("cases:correct-part", args=[case.pk, part.pk]))
    assert response.status_code == 200
    assert (
        AccessRecord.objects.filter(account=viewer_accessioner, kind=AccessKind.REVEALED).count()
        == 1
    )
    form = response.context["form"]
    pair = int(form["expected_revision"].value()), form["container_label"].value()
    assert pair in ((before, old_label), (before + 1, new_label)), (
        "The form mixed two committed versions."
    )


@pytest.mark.parametrize("surface", ["correct", "correct-part"])
def test_issued_record_identifies_which_identical_case_or_part_was_shown(
    surface, accession_args, supervisor, client
):
    from cases.models import Case
    from cases.services import accession_case

    client.force_login(supervisor)
    args = accession_args()
    args["parts"].append(dict(args["parts"][0]))
    first = Case.objects.get(pk=accession_case(actor=supervisor, **args).pk)
    if surface == "correct":
        second = accession_case(actor=supervisor, **args)
        addresses = [[first.pk], [second.pk]]
    else:
        addresses = [[first.pk, part.pk] for part in first.parts.order_by("pk")]
    timestamp = signing.b62_encode(int(timezone.now().timestamp()))
    with patch.object(signing.TimestampSigner, "timestamp", return_value=timestamp):
        claims = [hidden(client.get(reverse("cases:" + surface, args=ids))) for ids in addresses]
    individually_bound = bool(claims[0]["shown"]) and claims[0]["shown"] != claims[1]["shown"]
    assert individually_bound, (
        "Two independently opened forms for distinct records received identical evidence."
    )


def test_part_evidence_contains_a_keyed_digest_and_omits_marked_values(client, case, supervisor):
    part = case.parts.get()
    client.force_login(supervisor)
    form = hidden(client.get(reverse("cases:correct-part", args=[case.pk, part.pk])))
    payload = signing.loads(form["shown"], salt=views.SHOWN_SALT)
    assert payload["container_label"] == views._label_digest(part.container_label)
    assert part.container_label not in repr(payload)
    assert not {"age_value", "age_unit", "previous_container_label"}.intersection(payload)


@pytest.mark.django_db(transaction=True)
def test_stale_redraw_shows_the_label_and_revision_from_one_reading(
    client, case, viewer_accessioner, supervisor, monkeypatch
):
    from cases.tests.test_correction_pages import part_details

    part = case.parts.get()
    url = reverse("cases:correct-part", args=[case.pk, part.pk])
    client.force_login(viewer_accessioner)
    first = client.get(url)
    posted = part_details(part, container_label=part.container_label, pieces=2)
    posted.update(hidden(first))
    original = views._part_row

    def edit(revision, **changes):
        return issued.correct_part(
            actor=supervisor,
            case_id=case.pk,
            part_id=part.pk,
            expected_revision=revision,
            expected_patient=case.patient_id,
            expected_case_revision=case.revision,
            reason="Synthetic correction from receipt.",
            **changes,
        )

    edit(part.revision, containers=part.containers + 1)
    prior_revision = part.revision + 1
    next_label = "Synthetic label confirmed at intake."

    def edit_separately():
        try:
            edit(prior_revision, container_label=next_label)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        seen = []

        def concurrent_read(*args):
            row = original(*args)
            seen.append(row)
            if len(seen) == 2:
                pool.submit(edit_separately).result(timeout=15)
            return row

        monkeypatch.setattr(views, "_part_row", concurrent_read)
        refused = client.post(url, posted)
    assert len(seen) == 2 and refused.status_code == 200
    form = refused.context["form"]
    assert form.non_field_errors()
    assert (
        AccessRecord.objects.filter(account=viewer_accessioner, kind=AccessKind.REVEALED).count()
        == 2
    )
    pair = int(form["expected_revision"].value()), form["container_label"].value()
    assert pair in ((prior_revision, part.container_label), (prior_revision + 1, next_label)), (
        "Redraw mixed two committed versions."
    )


@pytest.mark.parametrize("colleague_changed_label", [True, False])
def test_reconciled_form_records_only_the_stored_label_served(
    colleague_changed_label, client, case, viewer_accessioner, supervisor
):
    from cases.tests.test_correction_pages import part_details

    part = case.parts.get()
    client.force_login(viewer_accessioner)
    url = reverse("cases:correct-part", args=[case.pk, part.pk])
    original = client.get(url)
    mine = "Invented label typed by first keeper"
    committed = (
        "Invented label typed by second keeper" if colleague_changed_label else part.container_label
    )
    changes = {"container_label": committed} if colleague_changed_label else {"pieces": 4}
    issued.correct_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=part.pk,
        expected_revision=part.revision,
        expected_case_revision=case.revision,
        expected_patient=case.patient_id,
        reason="Checked the synthetic container.",
        **changes,
    )
    posted = {**part_details(part, container_label=mine), **hidden(original)}
    reads = AccessRecord.objects.filter(account=viewer_accessioner, kind=AccessKind.REVEALED)
    assert reads.count() == 1
    with CaptureQueriesContext(connection) as captured:
        page = client.post(url, posted)
    assert page.status_code == 200 and page.context["form"].non_field_errors()
    assert any(
        q["sql"].startswith("SELECT") and '"cases_part"."container_label"' in q["sql"]
        for q in captured
    )
    assert mine.encode() in page.content
    assert (committed.encode() in page.content) == colleague_changed_label
    assert reads.count() == 1 + int(colleague_changed_label)


# The review's reproduction of CC-24's last branch (fix-verification-2.md), adopted: a person who
# must confirm first opens a part with no label while another keeper adds the first one.
@pytest.mark.confirmation
@pytest.mark.django_db(transaction=True)
def test_first_label_added_during_unconfirmed_open_yields_one_committed_part_version(
    client, accessioner, accession_args, viewer_accessioner, supervisor, monkeypatch
):
    record = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    part = record.parts.get()
    assert part.container_label == ""
    original_revision = part.revision
    path = reverse("cases:correct-part", args=[record.pk, part.pk])
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    writer = Client()
    writer.force_login(supervisor)
    data = controls(writer.get(path))
    replacement = "Invented label transcribed at accession"
    data.update(container_label=replacement, reason="Synthetic container text was rechecked.")
    client.force_login(viewer_accessioner)
    read = views._part_row
    commits = []

    def add_label():
        try:
            return writer.post(path, data).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:

        def between_reads(reader, pk, part_pk, label=False):
            row = read(reader, pk, part_pk, label)
            if reader.pk == viewer_accessioner.pk and not label and not commits:
                assert not row["has_label"]
                commits.append(pool.submit(add_label).result(timeout=15))
            return row

        monkeypatch.setattr(views, "_part_row", between_reads)
        shown = client.get(path)
    assert commits == [302]
    part.refresh_from_db()
    assert (part.revision, part.container_label) == (original_revision + 1, replacement)
    assert not AccessRecord.objects.filter(account=viewer_accessioner, kind=AccessKind.REVEALED)
    if shown.status_code == 302:
        assert urlsplit(shown.url).path == reverse("account-confirm-reveal")
    else:
        form = controls(shown)
        assert replacement.encode() not in shown.content
        assert (int(form["expected_revision"]), form["container_label"]) == (
            original_revision,
            "",
        ), "The page showed the prior blank label with the later labelled revision."
