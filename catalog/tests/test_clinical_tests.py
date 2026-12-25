"""The clinical test catalog's services: sections, specimen types and units, tests with their
result fields, and the version each change to a test writes."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError

from catalog import clinical_tests, services
from catalog.clinical_tests import add_field, create_test, update_field, update_test
from catalog.models import ClinicalSection, ClinicalTest, ResultField, SpecimenType, Unit
from catalog.revisions import checksum
from core.models import AuditEvent

from .conftest import READ_ONLY

pytestmark = pytest.mark.django_db


@pytest.fixture
def lists(keeper):
    """Two of each list a test names."""
    return {
        "chem": services.create_clinical_section(actor=keeper, code="chem", name=" Chemistry "),
        "heme": services.create_clinical_section(actor=keeper, code="HEME", name="Hematology"),
        "serum": services.create_specimen_type(
            actor=keeper, code="SERUM", name="Serum", container="Example tube"
        ),
        "urine": services.create_specimen_type(actor=keeper, code="URINE", name="Urine"),
        "mmol": services.create_unit(
            actor=keeper, code="MMOL-L", name="Millimoles per liter", symbol="mmol/L"
        ),
        "gram": services.create_unit(
            actor=keeper, code="G-L", name="Grams per liter", symbol="g/L"
        ),
    }


@pytest.fixture
def test_(keeper, lists):
    return create_test(
        actor=keeper,
        code="glu",
        name="Glucose",
        section=lists["chem"],
        specimen_types=[lists["serum"]],
        reason="Opened",
    )


def number(keeper, test, lists, **extra):
    values = {"code": "GLU", "name": "Glucose", "kind": "numeric", "unit": lists["mmol"]}
    return add_field(actor=keeper, test_id=test.pk, **{**values, "decimals": 1, **extra})


def choice(keeper, test, **extra):
    values = {"code": "LOOK", "name": "Appearance", "kind": "choice", "choices": ["Clear", "Hazy"]}
    return add_field(actor=keeper, test_id=test.pk, **{**values, **extra})


def change(keeper, record, reason="Corrected", revision=None, **data):
    record.refresh_from_db()
    call, key = (
        (update_test, "test_id") if isinstance(record, ClinicalTest) else (update_field, "field_id")
    )
    return call(
        actor=keeper,
        **{key: record.pk},
        expected_revision=record.revision if revision is None else revision,
        reason=reason,
        **data,
    )


def newest(test):
    return clinical_tests.latest_version(test)


# Sections, specimen types and units


def test_the_lists_a_test_names_are_kept_with_their_history(keeper, lists):
    chem = lists["chem"]
    assert (chem.code, chem.name) == ("CHEM", "Chemistry")
    services.update_clinical_section(
        actor=keeper, section_id=chem.pk, expected_revision=1, reason="Renamed", name="Core lab"
    )
    services.update_specimen_type(
        actor=keeper,
        specimen_type_id=lists["urine"].pk,
        expected_revision=1,
        reason="Named",
        container="Sterile cup",
    )
    services.update_unit(
        actor=keeper, unit_id=lists["gram"].pk, expected_revision=1, reason="Old", is_active=False
    )
    events = AuditEvent.objects.filter(action__endswith=".updated")
    assert {(e.object_type, e.reason, e.actor_id) for e in events} == {
        ("catalog.clinicalsection", "Renamed", keeper.pk),
        ("catalog.specimentype", "Named", keeper.pk),
        ("catalog.unit", "Old", keeper.pk),
    }
    renamed = events.get(object_type="catalog.clinicalsection")
    assert (renamed.before["name"], renamed.after["name"]) == ("Chemistry", "Core lab")


def test_a_stale_revision_and_a_taken_code_name_or_symbol_are_refused(keeper, lists):
    with pytest.raises(ValidationError, match="This unit changed"):
        services.update_unit(
            actor=keeper, unit_id=lists["mmol"].pk, expected_revision=9, reason="x", name="Other"
        )
    for values, message in (
        ({"code": "CHEM", "name": "Other"}, "already uses this code"),
        ({"code": "NEW", "name": "CHEMISTRY"}, "already has this name"),
    ):
        with pytest.raises(ValidationError, match=message):
            services.create_clinical_section(actor=keeper, **values)
    with pytest.raises(ValidationError, match="already has this symbol"):
        services.create_unit(actor=keeper, code="NEW", name="Other", symbol="mmol/L")


def test_a_symbol_is_kept_as_written_and_never_changes(keeper, lists):
    small = services.create_unit(actor=keeper, code="MG", name="Milligrams", symbol="mg")
    large = services.create_unit(actor=keeper, code="MEGA", name="Megagrams", symbol="Mg")
    cells = services.create_unit(actor=keeper, code="E3-UL", name="Thousands", symbol="10³/µL")
    assert [u.symbol for u in (small, large, cells)] == ["mg", "Mg", "10³/µL"]
    with pytest.raises(ValidationError, match="symbol never changes"):
        services.update_unit(
            actor=keeper, unit_id=small.pk, expected_revision=1, reason="x", symbol="g"
        )
    for symbol in ("", "   ", "mg\u200b/L", "mg\u200d/L", "mg\n/L"):
        with pytest.raises(ValidationError):
            services.create_unit(actor=keeper, code="BAD", name="Bad", symbol=symbol)


def test_a_unit_saved_with_the_wrong_code_is_retired_and_added_again(keeper, lists, test_):
    old = lists["mmol"]
    field = number(keeper, test_, lists)
    services.update_unit(
        actor=keeper, unit_id=old.pk, expected_revision=1, reason="Wrong code", is_active=False
    )
    new = services.create_unit(actor=keeper, code="MMOLL", name=old.name, symbol="mmol/L")
    # The field moves to the new unit, and its history tells the two apart.
    change(keeper, field, unit=new)
    assert newest(test_).data["test"]["fields"][0]["unit"]["code"] == "MMOLL"
    event = AuditEvent.objects.get(action="resultfield.updated")
    assert event.before["unit"] == "mmol/L (MMOL-L)" and event.after["unit"] == "mmol/L (MMOLL)"
    with pytest.raises(ValidationError) as refused:
        services.update_unit(
            actor=keeper, unit_id=old.pk, expected_revision=2, reason="Back", is_active=True
        )
    assert "symbol" in refused.value.message_dict


def test_names_keep_the_joiners_some_languages_are_spelled_with(keeper, test_):
    name = "می\u200cشود"
    field = choice(keeper, test_, name=name, choices=[name])
    assert (field.name, field.choices) == (name, [name])
    # A joiner alone shows nothing, and does not tell two choices apart.
    for values in (
        {"name": "\u200c"},
        {"name": "Other", "choices": ["\u200d"]},
        {"name": "Other", "choices": ["Clear", "Clear\u200c"]},
    ):
        with pytest.raises(ValidationError):
            choice(keeper, test_, code="OTHER", **values)


# Tests and versions


def test_a_new_test_starts_at_version_one(keeper, lists, test_):
    version = test_.versions.get()
    assert (test_.code, version.sequence, version.reason) == ("GLU", 1, "Opened")
    assert version.created_by == keeper
    assert version.data == {
        "format": "pl.clinical-test/1",
        "test": {
            "id": test_.pk,
            "code": "GLU",
            "name": "Glucose",
            "section": {"id": lists["chem"].pk, "code": "CHEM", "name": "Chemistry"},
            "specimen_types": [
                {
                    "id": lists["serum"].pk,
                    "code": "SERUM",
                    "name": "Serum",
                    "container": "Example tube",
                }
            ],
            "fields": [],
        },
    }
    assert version.data_sha256 == checksum(version.data)
    event = AuditEvent.objects.get(action="clinicaltest.created")
    assert (event.after["section"], event.after["specimen_types"]) == ("CHEM", ["SERUM"])


def test_numeric_choice_and_text_fields_each_write_the_next_version(keeper, lists, test_):
    glucose = number(keeper, test_, lists)
    ratio = number(keeper, test_, lists, code="RATIO", name="Ratio", unit=None, decimals=0)
    look = choice(keeper, test_)
    note = add_field(actor=keeper, test_id=test_.pk, code="note", name="Comment", kind="text")
    assert [f.position for f in (glucose, ratio, look, note)] == [10, 20, 30, 40]
    assert list(test_.versions.values_list("sequence", flat=True)) == [5, 4, 3, 2, 1]
    saved = newest(test_).data["test"]["fields"]
    unit = {"id": lists["mmol"].pk, "code": "MMOL-L", "symbol": "mmol/L"}
    assert [(f["code"], f["kind"], f["unit"], f["decimals"], f["choices"]) for f in saved] == [
        ("GLU", "numeric", unit, 1, []),
        ("RATIO", "numeric", None, 0, []),
        ("LOOK", "choice", None, None, ["Clear", "Hazy"]),
        ("NOTE", "text", None, None, []),
    ]


def test_an_earlier_version_keeps_what_the_test_was(keeper, lists, test_):
    look = choice(keeper, test_)
    before = newest(test_)
    kept = (before.data, before.data_sha256)
    change(keeper, look, choices=["Clear", "Hazy", "Cloudy"], name="Clarity")
    change(keeper, test_, section=lists["heme"], specimen_types=[lists["serum"], lists["urine"]])
    before.refresh_from_db()
    assert (before.data, before.data_sha256) == kept
    now = newest(test_)
    assert now.sequence == before.sequence + 2
    assert now.data["test"]["section"]["code"] == "HEME"
    assert now.data["test"]["fields"][0]["choices"] == ["Clear", "Hazy", "Cloudy"]
    # The field is the same record in both, so a result can follow it from version to version.
    assert now.data["test"]["fields"][0]["id"] == before.data["test"]["fields"][0]["id"] == look.pk


def test_retiring_a_test_writes_no_version_and_closes_its_fields(keeper, lists, test_):
    field = number(keeper, test_, lists)
    change(keeper, test_, is_active=False)
    assert newest(test_).sequence == 2
    event = AuditEvent.objects.get(action="clinicaltest.updated")
    assert (event.before["is_active"], event.after["is_active"]) == (True, False)
    for attempt in (
        lambda: choice(keeper, test_),
        lambda: change(keeper, field, name="Other"),
    ):
        with pytest.raises(ValidationError, match="is retired. Restore it"):
            attempt()
    change(keeper, test_, is_active=True)
    choice(keeper, test_)
    assert newest(test_).sequence == 3


def test_correcting_a_retired_field_writes_no_version(keeper, test_):
    look = choice(keeper, test_)
    change(keeper, look, is_active=False)
    before = newest(test_).sequence
    change(keeper, look, name="Clarity")
    assert newest(test_).sequence == before
    assert AuditEvent.objects.filter(action="resultfield.updated").count() == 2


def test_retiring_a_field_leaves_it_out_of_the_next_version(keeper, lists, test_):
    number(keeper, test_, lists)
    look = choice(keeper, test_)
    change(keeper, look, is_active=False)
    assert [f["code"] for f in newest(test_).data["test"]["fields"]] == ["GLU"]
    # Its code stays taken; its name is free for another field.
    with pytest.raises(ValidationError, match="already uses this code"):
        choice(keeper, test_, name="Other")
    choice(keeper, test_, code="LOOK2")
    with pytest.raises(ValidationError, match="has this name"):
        change(keeper, look, is_active=True)


def test_a_renamed_section_reaches_the_test_with_its_next_save(keeper, lists, test_):
    services.update_clinical_section(
        actor=keeper,
        section_id=lists["chem"].pk,
        expected_revision=1,
        reason="Renamed",
        name="Core laboratory",
    )
    assert newest(test_).data["test"]["section"]["name"] == "Chemistry"
    # Saving the test with nothing else changed takes the new name into a version, once.
    change(keeper, test_, reason="Takes the section's new name", name="Glucose")
    assert newest(test_).sequence == 2
    assert newest(test_).data["test"]["section"]["name"] == "Core laboratory"
    with pytest.raises(ValidationError, match="Change at least one detail"):
        change(keeper, test_, name="Glucose")


def test_retired_entries_stay_where_they_are_and_are_refused_anew(keeper, lists, test_):
    field = number(keeper, test_, lists)
    ratio = number(keeper, test_, lists, code="RATIO", name="Ratio", unit=None)
    for call, key, record in (
        (services.update_clinical_section, "section_id", lists["chem"]),
        (services.update_specimen_type, "specimen_type_id", lists["serum"]),
        (services.update_unit, "unit_id", lists["mmol"]),
    ):
        call(
            actor=keeper,
            **{key: record.pk},
            expected_revision=1,
            reason="Retired",
            is_active=False,
        )
    change(keeper, test_, name="Glucose, fasting", specimen_types=[lists["serum"]])
    change(keeper, field, decimals=2, unit=lists["mmol"])
    other = create_test(
        actor=keeper,
        code="OTHER",
        name="Other",
        section=lists["heme"],
        specimen_types=[lists["urine"]],
    )
    for attempt in (
        lambda: change(keeper, other, section=lists["chem"]),
        lambda: change(keeper, other, specimen_types=[lists["urine"], lists["serum"]]),
        lambda: number(keeper, other, lists),
        # The test's other field still uses the retired unit; that does not offer it again.
        lambda: number(keeper, test_, lists, code="NEW", name="New"),
        lambda: change(keeper, ratio, unit=lists["mmol"]),
        lambda: number(keeper, test_, lists, code="NEW", name="New", unit=lists["mmol"].pk + 999),
    ):
        with pytest.raises(ValidationError, match="is retired|Choose from the list"):
            attempt()


@pytest.mark.parametrize(
    ("values", "field"),
    [
        ({"kind": "numeric"}, "decimals"),
        ({"kind": "numeric", "decimals": 7}, "decimals"),
        ({"kind": "numeric", "decimals": True}, "decimals"),
        ({"kind": "numeric", "decimals": 1, "choices": ["A"]}, "choices"),
        ({"kind": "choice"}, "choices"),
        ({"kind": "choice", "choices": ["A", " a "]}, "choices"),
        ({"kind": "choice", "choices": ["A", " "]}, "choices"),
        ({"kind": "choice", "choices": ["A" * 81]}, "choices"),
        ({"kind": "choice", "choices": [f"C{n}" for n in range(51)]}, "choices"),
        ({"kind": "choice", "choices": ["A\u200bB"]}, "choices"),
        ({"kind": "choice", "choices": "AB"}, "choices"),
        ({"kind": "choice", "choices": ["A"], "decimals": 1}, "decimals"),
        ({"kind": "text", "choices": ["A"]}, "choices"),
        ({"kind": "date"}, "kind"),
    ],
)
def test_each_result_type_takes_its_own_details_only(keeper, test_, values, field):
    with pytest.raises(ValidationError) as refused:
        add_field(actor=keeper, test_id=test_.pk, code="F", name="Field", **values)
    assert field in refused.value.message_dict
    assert not ResultField.objects.exists() and newest(test_).sequence == 1


def test_what_never_changes_is_not_accepted(keeper, lists, test_):
    field = number(keeper, test_, lists)
    for name in ("kind", "code", "test"):
        with pytest.raises(TypeError):
            change(keeper, field, **{name: "text"})
    with pytest.raises(TypeError):
        change(keeper, test_, code="NEW")


def test_a_test_needs_a_specimen_type_and_a_reason(keeper, lists, test_):
    with pytest.raises(ValidationError, match="at least one specimen type"):
        create_test(actor=keeper, code="N", name="None", section=lists["chem"], specimen_types=[])
    with pytest.raises(ValidationError, match="at least one specimen type"):
        change(keeper, test_, specimen_types=[])
    with pytest.raises(ValidationError, match="reason is required"):
        change(keeper, test_, reason=" ", name="Other")


def test_a_stale_change_is_refused(keeper, lists, test_):
    field = number(keeper, test_, lists)
    change(keeper, field, decimals=2)
    change(keeper, test_, name="Glucose, fasting")
    with pytest.raises(ValidationError, match="This result field changed"):
        change(keeper, field, revision=1, decimals=3)
    with pytest.raises(ValidationError, match="This clinical test changed"):
        change(keeper, test_, revision=1, name="Late")
    assert newest(test_).sequence == 4


def test_only_those_who_keep_the_lists_change_them(make_user, portal_user, lists, test_, keeper):
    field = number(keeper, test_, lists)
    events = AuditEvent.objects.count()
    for person in (*(make_user(f"u-{role}", role) for role in READ_ONLY), portal_user):
        for attempt in (
            lambda who=person: services.create_clinical_section(actor=who, code="X", name="X"),
            lambda who=person: services.create_specimen_type(actor=who, code="X", name="X"),
            lambda who=person: services.create_unit(actor=who, code="X", name="X", symbol="x"),
            lambda who=person: create_test(
                actor=who,
                code="X",
                name="X",
                section=lists["chem"],
                specimen_types=[lists["serum"]],
            ),
            lambda who=person: change(who, test_, name="X"),
            lambda who=person: choice(who, test_),
            lambda who=person: change(who, field, name="X"),
        ):
            with pytest.raises(PermissionDenied):
                attempt()
    assert AuditEvent.objects.count() == events
    assert [m.objects.count() for m in (ClinicalSection, SpecimenType, Unit)] == [2, 2, 2]


def test_a_change_and_its_history_stand_or_fall_together(monkeypatch, keeper, lists, test_):
    def broken(**kwargs):
        raise DatabaseError("The history could not be written.")

    monkeypatch.setattr(clinical_tests, "record_event", broken)
    with pytest.raises(DatabaseError):
        number(keeper, test_, lists)
    assert not test_.fields.exists() and newest(test_).sequence == 1
