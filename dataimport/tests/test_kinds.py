"""What a file of each kind adds and changes, through the records' own services. Synthetic."""

import pytest
from django.core.exceptions import ValidationError

from catalog.models import CaseType, Fixative, Procedure, Stain, StainRevision
from catalog.services import create_stain
from clients.clinicians import create_clinician, update_affiliation
from clients.models import Client, Clinician, ClinicianAffiliation, ClinicianIdentifier
from dataimport import csvfile, importing
from dataimport.kinds import BY_SLUG, KINDS

from .support import errors, events, exported, preview, run, written

pytestmark = pytest.mark.django_db

LISTS = {
    "case-types": (CaseType, ["name", "kind", "prefix"], ["Example cases", "surgical", "QX"]),
    "procedures": (Procedure, ["name"], ["Example procedure"]),
    "fixatives": (Fixative, ["name"], ["Example fixative"]),
    "stains": (Stain, ["name", "kind", "needs_control"], ["Example stain", "special", "Yes"]),
}


@pytest.fixture
def clinician(keeper, clinic, scheme):
    return create_clinician(
        actor=keeper,
        client_id=clinic.pk,
        family_name="Example-Hale",
        given_names="Pat",
        phone="555-0177",
        identifiers=[(scheme, "00-17")],
    )


@pytest.mark.parametrize("slug", LISTS)
def test_a_reference_list_adds_changes_and_retires_by_code(slug, keeper):
    model, names, cells = LISTS[slug]
    done = run(slug, keeper, ["code", *names], ["zz1", *cells], reason="")
    assert (done.created, done.updated) == (1, 0)
    record = model.objects.get(code="ZZ1")
    assert record.name == cells[0] and record.is_active and record.revision == 1
    header = ["code", "name", "active"]
    done = run(slug, keeper, header, ["ZZ1", "Renamed", "no"])
    assert (done.created, done.updated, done.unchanged) == (0, 1, 0)
    record.refresh_from_db()
    assert (record.name, record.is_active, record.revision) == ("Renamed", False, 2)
    if slug == "stains":  # a rename is a new frozen revision
        assert StainRevision.objects.filter(stain=record).count() == 2


def test_a_new_record_can_come_in_retired(keeper):
    run("fixatives", keeper, ["code", "name", "active"], ["OLD1", "Old fixative", "no"])
    assert not Fixative.objects.get(code="OLD1").is_active


def test_choices_flags_and_capitals_are_read_leniently_and_refused_clearly(keeper):
    header = ["code", "name", "kind", "needs_control"]
    good = preview("stains", keeper, header, ["a", "Example A", "Special stain", "TRUE"])
    assert not good.failed
    shown = {name: after for name, _, after in good.rows[0].changes}
    assert shown == {"code": "A", "name": "Example A", "kind": "special", "needs_control": "yes"}
    bad = preview("stains", keeper, header, ["a", "Example A", "colour", "maybe"])
    assert errors(bad)[2][0].startswith("kind: Choose one of: ")
    assert errors(bad)[2][1] == "needs_control: Give yes or no."


def test_a_blank_cell_clears_a_missing_column_is_left_and_a_blank_flag_is_kept(keeper, clinic):
    Client.objects.filter(pk=clinic.pk).update(phone="555-0100", is_active=False)
    done = run("organizations", keeper, ["account_code", "city", "active"], ["exclin", "", ""])
    assert done.updated == 1
    clinic.refresh_from_db()
    assert (clinic.city, clinic.phone, clinic.is_active) == ("", "555-0100", False)
    assert clinic.account_number == "EXCLIN"


def test_an_earlier_row_can_be_the_parent_of_a_later_one(keeper):
    header = ["account_code", "name", "parent_account_code"]
    group, unit = ["GRP", "Example Group", ""], ["UNIT", "Example Unit", "grp"]
    assert errors(preview("organizations", keeper, header, unit, group)) == {
        2: ["No client organization has the account code grp."]
    }
    run("organizations", keeper, header, group, unit)
    assert Client.objects.get(account_number="UNIT").parent.name == "Example Group"
    # Capitals in a parent's code are no change.
    assert preview("organizations", keeper, header, unit).unchanged == 1
    # An empty cell takes the organization out of its group.
    run("organizations", keeper, header, ["UNIT", "Example Unit", ""])
    assert Client.objects.get(account_number="UNIT").parent is None


def test_a_service_refusal_names_the_file_column(keeper, clinic):
    header = ["account_code", "name", "email", "parent_account_code"]
    plan = preview("organizations", keeper, header, ["EXCLIN", "Example Clinic", "x", "EXCLIN"])
    (found,) = errors(plan).values()
    assert any(message.startswith("parent_account_code: ") for message in found)
    plan = preview("organizations", keeper, header, ["EXCLIN", "Example Clinic", "x", ""])
    assert errors(plan)[2] == ["email: Enter a valid email address."]


def test_a_name_that_exists_already_is_pointed_out(keeper, clinic, clinician):
    plan = preview("organizations", keeper, ["account_code", "name"], ["OTHER", "example clinic"])
    assert plan.rows[0].warnings == ["Another client organization already has this name."]
    header = ["identifiers", "family_name", "given_names", "account_codes"]
    plan = preview("clinicians", keeper, header, ["LOCAL:9", "example-hale", "PAT", "EXCLIN"])
    assert plan.rows[0].warnings == ["Another clinician already has this name."]


def test_a_clinician_is_added_with_every_identifier_and_organization(keeper, clinic, scheme):
    Client.objects.create(name="Example Annex", account_number="ANNEX")
    header = ["identifiers", "family_name", "account_codes", "phone", "urgent_contact"]
    row = ["local:A 1; LOCAL:B2", "Sample", "EXCLIN;annex", "555-0100", "phone"]
    run("clinicians", keeper, header, row, reason="")
    added = Clinician.objects.get()
    assert set(added.identifiers.values_list("value", flat=True)) == {"A 1", "B2"}
    assert set(added.affiliations.values_list("client__account_number", flat=True)) == {
        "EXCLIN",
        "ANNEX",
    }
    # The same clinician however the identifier is spaced.
    assert preview("clinicians", keeper, header[:2], ["LOCAL:a1", "Sample"]).unchanged == 1


def test_an_import_adds_links_and_identifiers_and_never_removes_one(keeper, clinic, clinician):
    Client.objects.create(name="Example Annex", account_number="ANNEX")
    header = ["identifiers", "account_codes"]
    done = run("clinicians", keeper, header, ["LOCAL:0017;LOCAL:55", "ANNEX"], reason="New post")
    assert done.updated == 1
    assert dict((name, after) for name, _, after in done.rows[0].changes) == {
        "identifiers": "LOCAL:55",
        "account_codes": "ANNEX (Example Annex)",
    }
    assert ClinicianIdentifier.objects.filter(clinician=clinician, is_active=True).count() == 2
    assert ClinicianAffiliation.objects.filter(clinician=clinician, is_active=True).count() == 2
    for action in ("clinician_identifier.added", "clinician_affiliation.added"):
        assert events(action)[-1].reason.startswith("New post\nImported from a CSV file with ")
    done = preview("clinicians", keeper, header, ["LOCAL:0017", ""])
    assert done.unchanged == 1


def test_clinicians_confirmed_as_different_may_share_an_identifier(
    keeper, clinic, clinician, scheme
):
    other = create_clinician(
        actor=keeper, client_id=clinic.pk, family_name="Sample", identifiers=[(scheme, "88")]
    )
    ClinicianIdentifier.objects.bulk_create(
        [ClinicianIdentifier(clinician=other, scheme=scheme, value="0017", value_key="0017")]
    )
    ClinicianIdentifier.objects.filter(clinician=other, value="88").update(is_active=False)
    file = written(importing.export_file(BY_SLUG["clinicians"]).decode("utf-8-sig"))
    plan = importing.preview(BY_SLUG["clinicians"], actor=keeper, file=file)
    assert not plan.failed and plan.unchanged == 2
    assert {row.found for row in plan.rows} == {clinician.pk, other.pk}
    # An inactive one's row is about them, not about the active one with the same identifier.
    Clinician.objects.filter(pk=other.pk).update(is_active=False)
    header = ["identifiers", "family_name", "given_names"]
    assert preview("clinicians", keeper, header, ["LOCAL:0017", "Sample", ""]).rows[0].found == (
        other.pk
    )
    # A name that is neither of theirs, or none, does not pick one of them.
    for row in (["LOCAL:0017", "Example-Hall", "Pat"], ["LOCAL:0017", "", ""]):
        assert "more than one clinician" in errors(preview("clinicians", keeper, header, row))[2][0]
    no_name = preview("clinicians", keeper, ["identifiers", "active"], ["LOCAL:0017", "yes"])
    assert no_name.failed
    # With the same name nothing tells them apart, not even that one is inactive.
    Clinician.objects.filter(pk=other.pk).update(family_name="Example-Hale", given_names="Sam")
    header = ["identifiers", "family_name", "active"]
    for active in ("yes", "no"):
        plan = preview("clinicians", keeper, header, ["LOCAL:0017", "Example-Hale", active])
        assert "more than one clinician" in errors(plan)[2][0]
    Clinician.objects.filter(pk=other.pk).update(is_active=True)
    # Two new rows may not: that is confirmed on a clinician's page.
    header = ["identifiers", "family_name", "account_codes"]
    rows = [["LOCAL:5", "One", "EXCLIN"], ["LOCAL:5;LOCAL:6", "Two", "EXCLIN"]]
    assert errors(preview("clinicians", keeper, header, *rows)) == {
        3: ["Line 2 is about the same clinician. Give each one row."]
    }
    # And a new clinician may not take one that is held.
    plan = preview("clinicians", keeper, header, ["LOCAL:0017;LOCAL:9", "New", "EXCLIN"])
    assert "more than one clinician" in errors(plan)[2][0]


def test_a_row_that_replaces_a_clinicians_whole_name_is_pointed_out(keeper, clinician):
    header = ["identifiers", "family_name", "given_names"]
    warned = ["The clinician who holds these identifiers has another name."]
    for family, given, warnings in (
        ("Newperson", "Sam", warned),
        ("Newname", "Pat", []),
        ("Example-Hale", "Patricia", []),
        ("EXAMPLE-HALE", "PAT", []),
        ("Newperson", "", warned),
    ):
        plan = preview("clinicians", keeper, header, ["LOCAL:0017", family, given])
        assert plan.rows[0].action == "update" and plan.rows[0].warnings == warnings
    Clinician.objects.filter(pk=clinician.pk).update(given_names="")
    plan = preview("clinicians", keeper, header, ["LOCAL:0017", "Newperson", ""])
    assert plan.rows[0].warnings == warned


def test_an_ended_link_is_restored_on_the_clinicians_page_only(keeper, clinic, clinician):
    link = clinician.affiliations.get()
    update_affiliation(
        actor=keeper, affiliation_id=link.pk, expected_revision=1, reason="Left", is_active=False
    )
    plan = preview("clinicians", keeper, ["identifiers", "account_codes"], ["LOCAL:0017", "EXCLIN"])
    assert plan.failed


def test_a_clinician_is_reactivated_before_and_deactivated_after_the_rest(
    keeper, clinic, clinician
):
    header = ["identifiers", "active"]
    run("clinicians", keeper, header, ["LOCAL:0017;LOCAL:55", "no"])
    clinician.refresh_from_db()
    assert not clinician.is_active and clinician.identifiers.count() == 2
    run("clinicians", keeper, header, ["LOCAL:0017;LOCAL:56", "yes"])
    clinician.refresh_from_db()
    assert clinician.is_active and clinician.identifiers.count() == 3


def test_clinicians_an_identifier_cannot_tell_apart_are_refused(keeper, clinic, clinician, scheme):
    create_clinician(
        actor=keeper, client_id=clinic.pk, family_name="Sample", identifiers=[(scheme, "88")]
    )
    header = ["identifiers", "family_name"]
    plan = preview(
        "clinicians",
        keeper,
        header,
        ["LOCAL:0017;LOCAL:88", "Neither"],
        ["OTHER:1", "Nobody"],
        ["17", "Nobody"],
        ["LOCAL:90", ""],
    )
    found = errors(plan)
    assert "more than one clinician" in found[2][0]
    named = preview("clinicians", keeper, header, ["LOCAL:0017;LOCAL:88", "Example-Hale"])
    assert "Another active clinician holds" in errors(named)[2][0]
    assert "no identifier scheme" in found[3][0]
    assert "a colon and the identifier" in found[4][0]
    assert found[5] == ["account_codes: Give an organization for a new clinician."]


@pytest.mark.parametrize("kind", KINDS, ids=lambda kind: kind.slug)
def test_an_exported_file_changes_nothing_when_it_is_imported_again(kind, keeper, clinician):
    unit = Client.objects.create(
        name="=Example, Unit", account_number="unit", parent=clinician.affiliations.get().client
    )
    Client.objects.create(name="Example without a code", parent=unit)
    CaseType.objects.create(code="QX", name="Example cases", kind="surgical", prefix="QX")
    for model in (Procedure, Fixative):
        model.objects.create(code="QX1", name="Text of an example")
        model.objects.create(code="QX2", name="+Retired example", is_active=False)
    run("stains", keeper, ["code", "name", "kind", "note"], ["QX", "Example", "ihc", "a\nb"])
    before = len(events())
    file = written(importing.export_file(kind).decode("utf-8-sig"))
    plan = importing.preview(kind, actor=keeper, file=file)
    assert plan.rows and not plan.failed and plan.unchanged == len(plan.rows)
    done = importing.import_file(kind, actor=keeper, file=file, outcome=plan.outcome)
    assert not done.changes_anything and len(events()) == before


def test_values_the_records_own_pages_accept_come_back_unchanged(keeper):
    """A tab in a name, separators and line breaks in notes: refused only in a new value."""
    Client.objects.create(name="Tab\there", account_number="TAB", notes="a\u2028b\r\nc\rd")
    create_stain(
        actor=keeper, code="QI", name="Example", kind="ihc", protocol_note="One\nTwo", reason="x"
    )
    for slug in ("organizations", "stains"):
        file = written(importing.export_file(BY_SLUG[slug]).decode("utf-8-sig"))
        plan = importing.preview(BY_SLUG[slug], actor=keeper, file=file)
        assert not plan.failed and plan.unchanged == len(plan.rows) == 1
    header = ["account_code", "name", "city", "notes"]
    plan = preview("organizations", keeper, header, ["TAB", "New\tname", "x\ny", "One\nTwo\tb"])
    assert errors(plan)[2] == [
        f"{name}: Remove the line break or control character." for name in ("name", "city")
    ]


def test_a_parent_without_an_account_code_is_kept_and_shown_when_replaced(keeper, clinic):
    parent = Client.objects.create(name="Uncoded Group")
    Client.objects.create(name="Unit", account_number="UNIT", parent=parent)
    header = ["account_code", "parent_account_code"]
    assert preview("organizations", keeper, header, ["UNIT", ""]).unchanged == 1
    plan = preview("organizations", keeper, header, ["UNIT", "EXCLIN"])
    assert plan.rows[0].changes == [
        ("parent_account_code", "Uncoded Group (no account code)", "EXCLIN (Example Clinic)")
    ]


@pytest.mark.parametrize("cell", ["", ";", ";;", '""', " ; "])
def test_a_clinician_row_without_an_identifier_is_refused(keeper, clinic, scheme, cell):
    header = ["identifiers", "family_name", "account_codes"]
    plan = preview("clinicians", keeper, header, [cell, "Sample", "EXCLIN"])
    assert errors(plan)[2] == ["identifiers: Give a value."]


def test_the_identifiers_and_account_codes_of_a_file_are_limited(keeper, scheme, monkeypatch):
    monkeypatch.setattr(csvfile, "MAX_VALUES", 3)
    header = ["identifiers", "account_codes"]
    with pytest.raises(ValidationError, match="more than 3 identifiers and account codes"):
        preview("clinicians", keeper, header, ["LOCAL:1;LOCAL:2", "A"], ["LOCAL:3", ""])


def test_an_export_places_parents_first_and_counts_what_it_leaves_out(clinic):
    Client.objects.create(name="A child", account_number="CHILD", parent=clinic)
    Client.objects.create(name="No code")
    assert [row["account_code"] for row in exported("organizations")] == ["EXCLIN", "CHILD"]
    assert BY_SLUG["organizations"].records()[1] == 1
    Clinician.objects.create(family_name="Without")
    assert exported("clinicians") == [] and BY_SLUG["clinicians"].records()[1] == 1


@pytest.mark.parametrize("kind", KINDS, ids=lambda kind: kind.slug)
def test_the_example_file_can_be_imported_once_its_names_exist(kind, keeper):
    from clients.setup import load_starter_schemes

    load_starter_schemes(actor=keeper, reason="Starter list")
    if kind.slug == "clinicians":
        Client.objects.create(name="Example Template Clinic", account_number="EXAMPLE01")
    file = written(importing.example_file(kind).decode("utf-8-sig"))
    plan = importing.preview(kind, actor=keeper, file=file)
    assert not plan.failed, errors(plan)
    assert plan.created == 1


def test_only_accounts_that_keep_a_kind_may_import_it(make_user):
    from dataimport.kinds import allowed_kinds

    def slugs(role):
        return {kind.slug for kind in allowed_kinds(make_user(f"r-{role}", role))}

    everything = {kind.slug for kind in KINDS}
    assert slugs("supervisor") == slugs("admin") == everything
    assert slugs("client_services") == {"organizations", "clinicians"}
    for role in ("pathologist", "billing", "histotechnologist", "cytotechnologist"):
        assert slugs(role) == set()
