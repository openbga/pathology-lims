"""One clock reading per change, and the order of a draft's changes and of a case's draft history
by number (signout.diagnosis, migration 0005): changes at one instant, a clock that reads earlier
than the case's latest revision, a replacement after the removal that freed its part, the creation
as the first revision, and a refusal of the database said as an ordinary refusal on the service
and the pages. The database's clock is pinned through signout.diagnosis._database_clock. Each
write commits (transactional tests). Synthetic data only."""

from contextlib import contextmanager
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from signout import diagnosis
from signout.diagnosis import REFUSED
from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.selectors import draft_history
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and its part ids
from signout.tests.diagnosis_helpers import change, columns_before_0005, draft, events, remove

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def pin(monkeypatch):
    """pin(moment): the database's clock reads `moment` from now on."""

    def pin(moment):
        monkeypatch.setattr(diagnosis, "_database_clock", lambda: moment)
        return moment

    return pin


def records():
    return {
        model: list(model.objects.order_by("pk").values())
        for model in (Diagnosis, DiagnosisPart, DiagnosisRevision, AuditEvent)
    }


def history(case):
    return list(
        DiagnosisRevision.objects.filter(case=case)
        .order_by("case_sequence")
        .values_list("case_sequence", "diagnosis_id", "number", "parts", "removed", "saved_at")
    )


# --- The service --------------------------------------------------------------------------------


def test_changes_at_one_instant_tie_and_keep_their_order(pin, pathologist, mine, ids):
    a, b = ids
    instant = pin(timezone.now())
    made = draft(pathologist, mine, [a], "Part A.")
    made = change(pathologist, made, [b], "Part B.")
    made = change(pathologist, made, [b], "Part B, reworded.")
    made = remove(pathologist, made)
    assert history(mine) == [
        (1, made.pk, 1, "A", False, instant),
        (2, made.pk, 2, "B", False, instant),
        (3, made.pk, 3, "B", False, instant),
        (4, made.pk, 4, "B", True, instant),
    ]
    assert list(
        made.links.order_by("pk").values_list(
            "part_id", "linked_in", "linked_at", "released_in", "released_at"
        )
    ) == [(a, 1, instant, 2, instant), (b, 2, instant, 4, instant)]
    assert made.created_at == made.updated_at == made.removed_at == instant
    assert [event.after["updated_at"] for event in events().order_by("occurred_at")] == [
        instant.isoformat()
    ] * 4


def test_a_clock_reading_earlier_than_the_cases_latest_takes_that_time(pin, pathologist, mine, ids):
    a, b = ids
    latest = pin(timezone.now() - timedelta(hours=1))
    first = draft(pathologist, mine, [a], "Part A.")
    pin(latest - timedelta(minutes=5))  # set back, or another server's clock
    first = change(pathologist, first, [a], "Part A, reworded.")
    other = draft(pathologist, mine, [b], "Part B.")  # a draft of its own: the case's latest
    first = remove(pathologist, first)
    times = [row[-1] for row in history(mine)]
    assert times == [latest] * 4  # a tie, never a moment later made up
    assert other.created_at == latest and first.removed_at == latest


def test_a_clock_reading_later_than_the_cases_latest_is_the_changes_time(
    pin, pathologist, mine, ids
):
    made = draft(pathologist, mine, ids[:1], "Part A.")
    later = pin(made.updated_at + timedelta(seconds=3))
    made = change(pathologist, made, ids, "Both parts.")
    assert made.updated_at == later == made.revisions.get(number=2).saved_at


def test_a_replacement_follows_the_removal_that_freed_its_part_whatever_the_clock(
    pin, pathologist, supervisor, mine, ids
):
    instant = pin(timezone.now())
    first = draft(pathologist, mine, ids[:1], "First.")
    first = remove(pathologist, first)
    pin(instant - timedelta(seconds=1))
    replacement = draft(pathologist, mine, ids[:1], "Replacement.")
    assert [(row.diagnosis_pk, row.number) for row in draft_history(supervisor, mine.pk)] == [
        (first.pk, 1),
        (first.pk, 2),
        (replacement.pk, 1),
    ]
    released = first.links.get()
    linked = replacement.links.get()
    assert released.released_at == linked.linked_at == instant


def test_a_drafts_creation_is_its_first_revision(pathologist, mine, ids):
    made = draft(pathologist, mine, ids, "Both parts.")
    made = change(pathologist, made, ids[:1], "Part A.")
    first = made.revisions.get(number=1)
    assert (made.created_by_id, made.created_at) == (first.saved_by_id, first.saved_at)
    assert made.updated_at >= made.created_at


@pytest.fixture
def wrong_letters(monkeypatch):
    """wrong_letters(): from now on the service writes each revision naming a part its draft does
    not cover; the database refuses it when the change's deferred rules are checked."""
    keep = diagnosis._keep_revision

    def keep_wrong(draft, letters, current, sequence, **kwargs):
        keep(draft, "Z", current, sequence, **kwargs)

    return lambda: monkeypatch.setattr(diagnosis, "_keep_revision", keep_wrong)


@pytest.mark.parametrize("operation", ["add", "change", "remove"])
def test_a_database_refusal_is_an_ordinary_refusal_and_saves_nothing(
    operation, wrong_letters, pathologist, mine, ids, monkeypatch
):
    made = draft(pathologist, mine, ids[:1], "Part A.")
    before = records()
    keep = diagnosis._keep_revision
    wrong_letters()
    with transaction.atomic():  # a caller's transaction goes on after the refusal
        with pytest.raises(ValidationError) as refused:
            if operation == "add":
                draft(pathologist, mine, ids[1:], "Part B.")
            elif operation == "change":
                change(pathologist, made, ids, "Both parts.")
            else:
                remove(pathologist, made)
        assert refused.value.messages == [REFUSED]
        assert refused.value.error_list[0].code == "refused"
        assert records() == before
        monkeypatch.setattr(diagnosis, "_keep_revision", keep)
        change(pathologist, made, ids, "Both parts, saved after the refusal.")
    made.refresh_from_db()
    assert made.revision == 2 and made.text == "Both parts, saved after the refusal."


# --- The pages ----------------------------------------------------------------------------------


def edit_url(made):
    return reverse("signout:diagnosis-edit", args=[made.case_id, made.pk])


def remove_url(made):
    return reverse("signout:diagnosis-remove", args=[made.case_id, made.pk])


def case_url(case):
    return reverse("signout:case", args=[case.pk])


def test_a_change_and_a_remove_at_one_instant_answer_as_usual(pin, client, pathologist, mine, ids):
    instant = pin(timezone.now())
    made = draft(pathologist, mine, ids[:1], "Part A.")
    client.force_login(pathologist)
    changed = client.post(
        edit_url(made),
        {"revision": 1, "parts": ids[1:], "text": "Part B.", "microscopic": "", "comment": ""},
    )
    assert changed.status_code == 302 and changed.url == case_url(mine)
    removed = client.post(remove_url(made), {"revision": 2}, follow=True)
    assert removed.status_code == 200
    assert any("Diagnosis removed." in str(m) for m in removed.context["messages"])
    made.refresh_from_db()
    assert made.removed_at == made.updated_at == made.created_at == instant
    assert [(row.diagnosis_pk, row.number) for row in removed.context["draft_history"]] == [
        (made.pk, 1),
        (made.pk, 2),
        (made.pk, 3),
    ]


def refused_change(wrong_letters, client, pathologist, mine, ids):
    """A Change posted while the database refuses the service's writes: (response, records before,
    records after)."""
    made = draft(pathologist, mine, ids[:1], "Part A.")
    before = records()
    wrong_letters()
    client.force_login(pathologist)
    response = client.post(
        edit_url(made),
        {
            "revision": 1,
            "parts": ids,
            "text": "Typed synthetic diagnosis.",
            "microscopic": "Typed synthetic microscopy.",
            "comment": "Typed synthetic comment.",
        },
    )
    return response, before, records()


def test_a_database_refusal_on_change_draws_the_form_again_with_the_typing(
    wrong_letters, client, pathologist, mine, ids
):
    response, before, after = refused_change(wrong_letters, client, pathologist, mine, ids)
    assert response.status_code == 200
    form = response.context["form"]
    assert form["text"].value() == "Typed synthetic diagnosis."
    assert form["microscopic"].value() == "Typed synthetic microscopy."
    assert form["comment"].value() == "Typed synthetic comment."
    assert after == before
    assert any(error.startswith("Nothing was saved") for error in form.non_field_errors())


@pytest.mark.xfail(
    strict=True,
    reason="signout/diagnosis_views.py draws a refused form from a new reading only, which cannot "
    "see why the database refused: the redraw must say the service's REFUSED (code 'refused').",
)
def test_a_database_refusal_on_change_says_the_database_refused_it(
    wrong_letters, client, pathologist, mine, ids
):
    response, _before, _after = refused_change(wrong_letters, client, pathologist, mine, ids)
    assert REFUSED in response.context["form"].non_field_errors()


def test_a_database_refusal_on_remove_returns_to_the_case_with_the_message(
    wrong_letters, client, pathologist, mine, ids
):
    made = draft(pathologist, mine, ids[:1], "Part A.")
    before = records()
    wrong_letters()
    client.force_login(pathologist)
    response = client.post(remove_url(made), {"revision": 1})
    assert response.status_code == 302 and response.url == case_url(mine)
    page = client.get(response.url)
    assert page.status_code == 200
    assert any(REFUSED in str(m) for m in page.context["messages"])
    assert records() == before


# --- Rows written before 0005 -------------------------------------------------------------------

PRIOR = "0004_diagnosis_database_rules"
NUMBERED = "0005_diagnosis_revision_rules"


def migrate(name):
    MigrationExecutor(connection).migrate([("signout", name)])


@contextmanager
def on_0004():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes("signout")
    try:
        migrate(PRIOR)
        yield
    finally:
        MigrationExecutor(connection).migrate(latest)


def write_0004_draft(case, author, part_ids, letters, when):
    """A draft as the service before 0005 wrote it: one time for the draft, links and revision."""
    row = Diagnosis.objects.create(
        case=case,
        text="Legacy.",
        created_by=author,
        created_at=when,
        updated_by=author,
        updated_at=when,
    )
    for pk in part_ids:
        DiagnosisPart.objects.create(diagnosis=row, part_id=pk, linked_at=when)
    DiagnosisRevision.objects.create(
        diagnosis=row, number=1, text=row.text, parts=letters, saved_by=author, saved_at=when
    )
    return row


def test_rows_written_before_0005_are_numbered_in_the_order_they_were_written(
    pathologist, mine, ids
):
    when = timezone.now() - timedelta(days=1)  # one instant for all three saves
    a = ids[0]
    with on_0004():
        with columns_before_0005(), transaction.atomic():
            first = write_0004_draft(mine, pathologist, [a], "A", when)
            Diagnosis.objects.filter(pk=first.pk).update(
                revision=2, removed_at=when, removed_by=pathologist
            )
            DiagnosisPart.objects.filter(diagnosis=first).update(released_at=when)
            DiagnosisRevision.objects.create(
                diagnosis=first,
                number=2,
                text=first.text,
                parts="A",
                removed=True,
                saved_by=pathologist,
                saved_at=when,
            )
            replacement = write_0004_draft(mine, pathologist, [a], "A", when)
        migrate(NUMBERED)
        assert history(mine) == [
            (1, first.pk, 1, "A", False, when),
            (2, first.pk, 2, "A", True, when),
            (3, replacement.pk, 1, "A", False, when),
        ]
        assert list(
            DiagnosisPart.objects.filter(part_id=a)
            .order_by("pk")
            .values_list("diagnosis_id", "linked_in", "released_in")
        ) == [(first.pk, 1, 2), (replacement.pk, 1, None)]
        # And the upgraded draft is changed and removed as any other.
        replacement = change(pathologist, replacement, ids, "Both parts.")
        replacement = remove(pathologist, replacement)
        assert [row[1:3] for row in history(mine)][3:] == [(replacement.pk, 2), (replacement.pk, 3)]


def test_rows_before_0005_that_disagree_stop_the_upgrade(pathologist, mine, ids):
    when = timezone.now() - timedelta(days=1)
    with on_0004():
        with columns_before_0005(), transaction.atomic():
            # Two links, a revision naming one: not what the service wrote.
            row = write_0004_draft(mine, pathologist, ids, "A", when)
        with pytest.raises(RuntimeError, match=f"cannot number diagnosis draft {row.pk}"):
            migrate(NUMBERED)
        assert ("signout", NUMBERED) not in MigrationExecutor(connection).loader.applied_migrations
        with connection.cursor() as cursor:  # so that the test's database migrates back
            cursor.execute(
                "TRUNCATE signout_diagnosisrevision, signout_diagnosispart, signout_diagnosis"
            )
