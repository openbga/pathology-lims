"""All rows or none, exactly as previewed. Synthetic data only."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from catalog.models import Fixative
from catalog.services import update_fixative
from clients.models import Client
from dataimport import importing
from dataimport.kinds import BY_SLUG

from .support import as_file, errors, events, preview, run

pytestmark = pytest.mark.django_db
FIXATIVES = BY_SLUG["fixatives"]
HEADER = ["code", "name"]


@pytest.fixture
def formalin(db):
    return Fixative.objects.create(code="FORM", name="Example formalin")


def commit(actor, file, outcome, **kwargs):
    return importing.import_file(FIXATIVES, actor=actor, file=file, outcome=outcome, **kwargs)


def test_a_preview_saves_nothing_and_shows_what_would_change(keeper, formalin):
    plan = preview("fixatives", keeper, HEADER, ["FORM", "Renamed"], ["NEW", "New one"])
    assert [(row.action, row.changes) for row in plan.rows] == [
        ("update", [("name", "Example formalin", "Renamed")]),
        ("create", [("code", "", "NEW"), ("name", "", "New one")]),
    ]
    formalin.refresh_from_db()
    assert formalin.name == "Example formalin" and Fixative.objects.count() == 1
    assert events() == []


def test_one_row_that_cannot_be_saved_keeps_every_row_out(keeper, formalin):
    file = as_file(HEADER, ["NEW", "New one"], ["BAD CODE!", "Other"], ["", "No code"])
    plan = importing.preview(FIXATIVES, actor=keeper, file=file)
    assert set(errors(plan)) == {3, 4}
    with pytest.raises(importing.Refused):
        commit(keeper, file, plan.outcome)
    assert Fixative.objects.count() == 1 and events() == []


def test_a_record_named_twice_is_refused(keeper, clinic):
    plan = preview(
        "organizations", keeper, ["account_code", "name"], ["exclin", "A"], ["EXCLIN", "B"]
    )
    assert errors(plan) == {3: ["Line 2 is about the same client organization. Give each one row."]}


def test_a_record_changed_after_the_preview_is_reviewed_again(keeper, formalin):
    file = as_file(HEADER, ["FORM", "Renamed"], ["NEW", "New one"])
    seen = importing.preview(FIXATIVES, actor=keeper, file=file)
    update_fixative(
        actor=keeper,
        fixative_id=formalin.pk,
        expected_revision=1,
        reason="Meanwhile",
        name="Meanwhile",
    )
    with pytest.raises(importing.Refused) as refused:
        commit(keeper, file, seen.outcome, reason="Corrected")
    assert refused.value.plan.rows[0].changes == [("name", "Meanwhile", "Renamed")]
    assert Fixative.objects.get().name == "Meanwhile"
    commit(keeper, file, refused.value.plan.outcome, reason="Corrected")
    assert Fixative.objects.count() == 2


@pytest.mark.parametrize("reason", ["", "  "])
def test_changing_records_needs_a_reason(keeper, formalin, reason):
    file = as_file(HEADER, ["FORM", "Renamed"])
    seen = importing.preview(FIXATIVES, actor=keeper, file=file)
    with pytest.raises(ValidationError, match="A reason is required"):
        commit(keeper, file, seen.outcome, reason=reason)
    formalin.refresh_from_db()
    assert formalin.name == "Example formalin"


def test_each_record_keeps_who_why_and_which_file(keeper, formalin):
    done = run("fixatives", keeper, HEADER, ["FORM", "Renamed"], ["NEW", "New one"])
    changed, added = events("fixative.updated"), events("fixative.created")
    assert len(events()) == 2
    for event in (*changed, *added):
        assert event.actor == keeper
        assert done.file.sha256 in event.reason
    assert changed[0].reason.startswith("Corrected list\n")
    assert added[0].reason.startswith("Imported from a CSV file")


def test_an_account_that_lost_its_role_or_is_a_client_is_refused(keeper, make_user, clinic):
    file = as_file(HEADER, ["NEW", "New one"])
    seen = importing.preview(FIXATIVES, actor=keeper, file=file)
    held = User.objects.get(pk=keeper.pk)
    assert FIXATIVES.can(held)  # reads the roles as they are now
    keeper.groups.clear()
    portal = make_user("portal", client=clinic)
    for actor in (held, portal, make_user("reader", "pathologist")):
        with pytest.raises(PermissionDenied):
            commit(actor, file, seen.outcome)
        with pytest.raises(PermissionDenied):
            importing.preview(FIXATIVES, actor=actor, file=file)
    assert not Fixative.objects.exists()


def test_clinician_values_stay_out_of_the_audit_payload(keeper, clinic, scheme):
    run(
        "clinicians",
        keeper,
        ["identifiers", "family_name", "phone", "account_codes"],
        ["LOCAL:Q-771", "Zzfamily", "555-0177", "EXCLIN"],
    )
    text = " ".join(f"{event.before} {event.after} {event.reason}" for event in events())
    assert "Zzfamily" not in text and "555-0177" not in text


def test_a_token_opens_only_for_its_account_and_kind(keeper, make_user, monkeypatch):
    plan = preview("fixatives", keeper, HEADER, ["NEW", "New one"])
    token = importing.sign(keeper, plan)
    file, outcome, needs_reason = importing.unsign(keeper, FIXATIVES, token)
    assert (file, outcome, needs_reason) == (plan.file, plan.outcome, False)
    for actor, kind, text in (
        (make_user("second", "supervisor"), FIXATIVES, token),
        (keeper, BY_SLUG["procedures"], token),
        (keeper, FIXATIVES, token[:-2]),
        (keeper, FIXATIVES, ""),
    ):
        with pytest.raises(ValidationError, match="expired or could not be verified"):
            importing.unsign(actor, kind, text)
    monkeypatch.setattr(importing, "REVIEW_SECONDS", -1)
    with pytest.raises(ValidationError, match="expired"):
        importing.unsign(keeper, FIXATIVES, token)


def test_two_account_codes_that_differ_in_capitals_are_refused(keeper, clinic):
    Client.objects.bulk_create([Client(name="Other", account_number="exclin")])
    plan = preview("organizations", keeper, ["account_code", "name"], ["EXCLIN", "A"])
    assert "written with different capitals" in errors(plan)[2][0]
