"""Functional checks for the transaction and clock of one change. Synthetic data only.

Adopted from the review's final transaction module: its D18 checks (a caller's transaction and
constraint modes) and its D20 check (the refusal log). The D20 check is adapted to the
coordinator's decision on D20: the log line names the rule by its SQLSTATE and its constraint or
trigger, and carries nothing else (no message text of the database, no typed value)."""

import logging

import pytest
from django.db import IntegrityError, connection, transaction
from django.urls import reverse

from clients.models import Client, ClientSite
from signout import diagnosis
from signout.models import Diagnosis, DiagnosisRevision
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic case fixtures
from signout.tests.diagnosis_helpers import draft, events, post_diagnosis

pytestmark = pytest.mark.django_db(transaction=True)


def next_client_id():
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence('clients_client', 'id'))")
        return cursor.fetchone()[0]


def create_site(client_id):
    return ClientSite.objects.create(client_id=client_id, name="Synthetic research site")


def site_client_fk():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'clients_clientsite'::regclass "
            "AND confrelid = 'clients_client'::regclass AND contype = 'f' AND condeferrable"
        )
        (name,) = cursor.fetchone()
    return connection.ops.quote_name(name)


@pytest.mark.parametrize("with_draft", [False, True], ids=["control", "draft-service"])
def test_complete_outer_transaction_may_finish_its_unrelated_deferred_relation_after_draft(
    with_draft, pathologist, mine, ids
):
    client_id = next_client_id()
    with transaction.atomic():
        site = create_site(client_id)
        if with_draft:
            draft(pathologist, mine, ids[:1], "Synthetic diagnosis.")
        Client.objects.create(id=client_id, name="Synthetic research client")
    site.refresh_from_db()
    assert site.client.name == "Synthetic research client"
    assert Diagnosis.objects.filter(case=mine).count() == int(with_draft)


@pytest.mark.parametrize("with_draft", [False, True], ids=["control", "draft-service"])
def test_caller_keeps_its_immediate_check_on_an_unrelated_foreign_key(
    with_draft, pathologist, mine, ids
):
    client_id = next_client_id()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET CONSTRAINTS {site_client_fk()} IMMEDIATE")
        if with_draft:
            draft(pathologist, mine, ids[:1], "Synthetic diagnosis.")
        with pytest.raises(IntegrityError), transaction.atomic():
            create_site(client_id)
        Client.objects.create(id=client_id, name="Synthetic research client")
    assert not ClientSite.objects.filter(client_id=client_id).exists()


def test_complete_draft_saves_in_a_caller_that_checks_constraints_immediately(
    pathologist, mine, ids
):
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        saved = draft(pathologist, mine, ids, "Synthetic initial diagnosis.")
    assert saved.revisions.get(number=1).text == saved.text


@pytest.mark.parametrize("entry", ["add", "change"])
def test_refused_transaction_keeps_all_entered_fields_and_the_prior_records(
    entry, monkeypatch, client, pathologist, mine, ids, caplog
):
    saved = draft(pathologist, mine, ids[:1], "Stored wording.")
    before_count = events().count()
    if entry == "add":
        url = reverse("signout:diagnosis-new", args=[mine.pk])
        selected, claim = ids[1:], 0
    else:
        url = reverse("signout:diagnosis-edit", args=[mine.pk, saved.pk])
        selected, claim = ids, 1
    writer = diagnosis._keep_revision

    def incomplete_snapshot(row, letters, actor, number, **kwargs):
        writer(row, "ZZ", actor, number, **kwargs)

    monkeypatch.setattr(diagnosis, "_keep_revision", incomplete_snapshot)
    client.force_login(pathologist)
    assert client.get(url).status_code == 200
    typed = {
        "text": "Synthetic working diagnosis.",
        "microscopic": "Synthetic microscopy.",
        "comment": "Synthetic comment.",
    }
    with caplog.at_level(logging.WARNING, logger="signout.diagnosis"):
        response = post_diagnosis(client, url, {"revision": claim, "parts": selected, **typed})
    assert response.status_code == 200
    form = response.context["form"]
    assert list(form.non_field_errors()) == [diagnosis.REFUSED]
    assert {name: form[name].value() for name in typed} == typed
    assert [int(value) for value in form["parts"].value()] == selected
    assert int(form["revision"].value()) == claim
    assert DiagnosisRevision.objects.count() == Diagnosis.objects.count() == 1
    assert events().count() == before_count
    saved.refresh_from_db()
    assert saved.text == "Stored wording." and saved.revision == 1
    messages = [r.getMessage() for r in caplog.records if r.name == "signout.diagnosis"]
    assert len(messages) == 1
    assert "sqlstate=23514" in messages[0]
    assert all(value not in messages[0] for value in typed.values())
    # Adapted (D20): the SQLSTATE and the rule's name, and nothing more.
    assert (
        messages[0].split(maxsplit=1)[-1]
        == "sqlstate=23514 constraint=signout_diagnosis_change_is_saved"
    )
