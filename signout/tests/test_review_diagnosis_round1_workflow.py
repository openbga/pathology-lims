"""Attribution, rollback and non-clinical outputs of ordinary synthetic draft workflows."""

import logging
from html.parser import HTMLParser

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.urls import reverse

from accounts.models import KeptDraft
from core.models import AuditEvent
from signout.models import DiagnosisPart, DiagnosisRevision
from signout.tests.diagnosis_helpers import *  # noqa: F403 - shared synthetic case fixtures
from signout.tests.diagnosis_helpers import change, draft, post_diagnosis, remove


class Addresses(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = []

    def handle_starttag(self, tag, attrs):
        self.values.extend(value for name, value in attrs if name in {"href", "action", "src"})


@pytest.mark.django_db
def test_normal_read_write_and_refusal_keep_marked_identity_out_of_side_effects(
    client, pathologist, mine, ids, patient, caplog
):
    caplog.set_level(logging.INFO, logger="pathology_lims.request")
    client.force_login(pathologist)
    new = reverse("signout:diagnosis-new", args=[mine.pk])
    markers = [patient.family_name, patient.given_names, str(patient.birth_date)]
    wording = "Independent synthetic descriptive wording."
    posted = {"parts": ids, "revision": 0, "text": wording}
    response = post_diagnosis(client, new, posted, follow=True)
    assert response.status_code == 200
    responses = [response]
    saved = mine.diagnoses.get()
    edit = reverse("signout:diagnosis-edit", args=[mine.pk, saved.pk])
    responses.append(client.get(edit))
    responses.append(post_diagnosis(client, edit, {**posted, "revision": 0}))
    responses.append(client.get(reverse("signout:preview", args=[mine.pk])))
    for answer in responses:
        html = answer.content.decode()
        assert all(marker not in html for marker in markers)
        addresses = Addresses()
        addresses.feed(html)
        notices = [str(m) for m in get_messages(answer.wsgi_request)]
        public = str(addresses.values + notices + list(answer.headers.values()))
        assert all(value not in public for value in [*markers, wording])
        assert "data-vr-kept" not in html and "no-store" in answer.headers["Cache-Control"]
    assert not KeptDraft.objects.exists()
    events = AuditEvent.objects.filter(object_type="signout.diagnosis")
    event = events.get()
    assert event.after["diagnosis"] == wording
    assert all(value not in str([event.after, event.before]) for value in markers)
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "pathology_lims.request"]
    assert lines
    assert all(value not in str(lines) for value in [*markers, wording])


@pytest.mark.django_db(transaction=True)
def test_removal_is_the_last_revision_even_for_a_model_transaction(pathologist, mine, ids):
    saved = draft(pathologist, mine, ids)
    ended = remove(pathologist, saved)
    end = ended.revisions.get(number=2)
    assert (
        end.removed and not DiagnosisPart.objects.filter(diagnosis=ended, released_at=None).exists()
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        DiagnosisRevision.objects.create(
            diagnosis=ended,
            number=3,
            text=end.text,
            parts=end.parts,
            saved_by=pathologist,
            saved_at=end.saved_at,
            removed=False,
        )
    assert list(ended.revisions.values_list("number", flat=True)) == [1, 2]


@pytest.mark.django_db
@pytest.mark.parametrize("delete", [False, True])
def test_raw_history_rows_remain_immutable(pathologist, mine, ids, delete):
    saved = draft(pathologist, mine, ids)
    first = saved.revisions.get()
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        if delete:
            cursor.execute("DELETE FROM signout_diagnosisrevision WHERE id = %s", [first.pk])
        else:
            cursor.execute(
                "UPDATE signout_diagnosisrevision SET text = %s WHERE id = %s",
                ["Synthetic replacement", first.pk],
            )
    first.refresh_from_db()
    assert first.text == saved.text


@pytest.mark.django_db
def test_another_cases_draft_keeps_its_real_parent_on_all_edit_addresses(
    client, pathologist, mine, another_case, ids
):
    from signout.services import take_case

    take_case(actor=pathologist, case_id=another_case.pk, seen=None)
    saved = draft(pathologist, mine, ids)
    alien_part = another_case.parts.get()
    client.force_login(pathologist)
    wrong_edit = reverse("signout:diagnosis-edit", args=[another_case.pk, saved.pk])
    wrong_remove = reverse("signout:diagnosis-remove", args=[another_case.pk, saved.pk])
    assert client.get(wrong_edit).status_code == 404
    assert (
        post_diagnosis(
            client, wrong_edit, {"parts": [alien_part.pk], "text": "Synthetic", "revision": 1}
        ).status_code
        == 404
    )
    result = client.post(wrong_remove, {"revision": 1}, follow=True)
    assert result.status_code == 200 and "no longer a draft of the case" in result.content.decode()
    with pytest.raises(ValidationError):
        change(pathologist, saved, [alien_part.pk], "Synthetic")
    saved.refresh_from_db()
    assert saved.revision == 1 and saved.removed_at is None
    assert saved.revisions.count() == 1 and not another_case.diagnoses.exists()


@pytest.mark.django_db(transaction=True)
def test_an_active_draft_keeps_at_least_one_part(pathologist, mine, ids):
    saved = change(pathologist, draft(pathologist, mine, ids[:1]), ids[:1], "Reworded.")
    link = saved.links.get()
    # A release names the change of the draft that released it, by number and time (migration
    # 0005): here the draft's last change, which keeps the part.
    with pytest.raises(IntegrityError, match="covers at least one part"), transaction.atomic():
        saved.links.filter(pk=link.pk).update(
            released_in=saved.revision, released_at=saved.updated_at
        )
    assert saved.links.filter(released_at=None).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("field", ["saved_by", "saved_at", "removed", "microscopic", "comment"])
def test_a_revision_agrees_with_the_author_and_state_of_the_save(
    field, mine, ids, pathologist, pathologist_two
):
    from datetime import timedelta

    from signout.models import Diagnosis

    original = draft(pathologist, mine, ids[:1], "First.")
    when = original.updated_at + timedelta(seconds=3)
    values = dict(saved_by=pathologist, saved_at=when, removed=False, microscopic="", comment="")
    values[field] = {
        "saved_by": pathologist_two,
        "saved_at": original.updated_at,
        "removed": True,
        "microscopic": "Different description.",
        "comment": "Different comment.",
    }[field]
    with pytest.raises(IntegrityError), transaction.atomic():
        Diagnosis.objects.filter(pk=original.pk).update(revision=2, updated_at=when, text="Second.")
        DiagnosisRevision.objects.create(
            diagnosis=original, number=2, text="Second.", parts="A", **values
        )
    original.refresh_from_db()
    assert original.revision == 1 and original.revisions.count() == 1
