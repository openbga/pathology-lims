"""The pages of Clinical tests: who reads and changes them, the forms, and the version page."""

import pytest
from django.urls import reverse

from catalog import clinical_tests, services
from catalog.models import ClinicalSection, ClinicalTest, SpecimenType, Unit
from core.models import AuditEvent

from .conftest import KEEPERS, READ_ONLY

pytestmark = pytest.mark.django_db
LISTS = ("clinical-test", "clinical-section", "specimen-type", "unit")


@pytest.fixture
def glucose(keeper):
    section = services.create_clinical_section(actor=keeper, code="CHEM", name="Chemistry")
    serum = services.create_specimen_type(
        actor=keeper, code="SERUM", name="Serum", container="Example tube"
    )
    unit = services.create_unit(actor=keeper, code="MMOL-L", name="Millimoles", symbol="mmol/L")
    test = clinical_tests.create_test(
        actor=keeper, code="GLU", name="Glucose", section=section, specimen_types=[serum]
    )
    clinical_tests.add_field(
        actor=keeper,
        test_id=test.pk,
        code="GLU",
        name="Glucose level",
        kind="numeric",
        unit=unit,
        decimals=1,
    )
    return test


def url(name, *args):
    return reverse(f"catalog:{name}", args=args)


def pages(test):
    """(read pages, change pages) with records on them."""
    field = test.fields.first()
    kinds = {
        "clinical-test": test,
        "clinical-section": test.section,
        "specimen-type": test.specimen_types.first(),
        "unit": field.unit,
    }
    read = [url("clinical-test-version", test.pk, 1)]
    edit = [url("result-field-create", test.pk), url("result-field-edit", test.pk, field.pk)]
    for route, record in kinds.items():
        read += [url(f"{route}-list"), url(f"{route}-detail", record.pk)]
        edit += [url(f"{route}-create"), url(f"{route}-edit", record.pk)]
    return read, edit


def test_every_staff_role_reads_and_only_keepers_change(client, make_user, glucose):
    read, edit = pages(glucose)
    for role in (*KEEPERS, *READ_ONLY):
        client.force_login(make_user(f"u-{role}", role))
        expected = 200 if role in KEEPERS else 403
        assert {client.get(page).status_code for page in read} == {200}, role
        assert {client.get(page).status_code for page in edit} == {expected}, role
        assert role in KEEPERS or {client.post(page).status_code for page in edit} == {403}
        shown = client.get(url("clinical-test-detail", glucose.pk)).content.decode()
        for page in (
            url("result-field-create", glucose.pk),
            url("result-field-edit", glucose.pk, glucose.fields.get().pk),
            url("clinical-test-edit", glucose.pk),
        ):
            assert (f'href="{page}"' in shown) == (role in KEEPERS), (role, page)


def test_portal_accounts_and_visitors_read_nothing(client, portal_user, glucose):
    read, edit = pages(glucose)
    assert {client.get(page).status_code for page in read + edit} == {302}
    client.force_login(portal_user)
    assert not {client.get(page).status_code for page in read + edit} & {200}


def test_a_laboratory_sets_up_a_test_from_nothing(client, keeper):
    client.force_login(keeper)
    empty = client.get(url("clinical-test-list")).content.decode()
    assert "No clinical tests yet" in empty and "Each needs a section" in empty
    for route, values in (
        ("clinical-section", {"name": "Hematology", "code": "heme"}),
        ("specimen-type", {"name": "Whole blood", "code": "WB", "container": "Example tube"}),
        ("unit", {"name": "Grams per liter", "code": "G-L", "symbol": "g/L"}),
    ):
        assert client.post(url(f"{route}-create"), values).status_code == 302, route
    response = client.post(
        url("clinical-test-create"),
        {
            "name": "Hemoglobin",
            "code": "hgb",
            "section": ClinicalSection.objects.get().pk,
            "specimen_types": [SpecimenType.objects.get().pk],
        },
    )
    test = ClinicalTest.objects.get()
    assert response.url == url("clinical-test-detail", test.pk)
    assert "No result fields yet" in client.get(response.url).content.decode()
    page = client.get(url("result-field-create", test.pk))
    assert page.context["form"]["position"].value() == 10
    for values in (
        {
            "name": "Hemoglobin",
            "code": "hgb",
            "kind": "numeric",
            "position": 10,
            "unit": Unit.objects.get().pk,
            "decimals": 0,
        },
        {
            "name": "Smear",
            "code": "SMEAR",
            "kind": "choice",
            "position": 20,
            "choices": " Normal \r\n\r\nAbnormal\r\n",
        },
    ):
        assert client.post(url("result-field-create", test.pk), values).status_code == 302
    assert [f.choices for f in test.fields.order_by("position")] == [[], ["Normal", "Abnormal"]]
    shown = client.get(response.url).content.decode()
    for text in ("g/L, 0 decimal places", "Normal, Abnormal", "Whole blood (Example tube)"):
        assert text in shown
    assert test.versions.count() == 3


def test_a_refused_field_says_what_to_correct_and_keeps_the_typing(client, keeper, glucose):
    client.force_login(keeper)
    page = client.post(
        url("result-field-create", glucose.pk),
        {"name": "Look", "code": "LOOK", "kind": "text", "position": 20, "choices": "Clear"},
    )
    assert page.status_code == 200
    assert page.context["form"].errors == {"choices": ["Only a choice from a list has choices."]}
    assert ">\nClear</textarea>" in page.content.decode()
    page = client.post(
        url("result-field-create", glucose.pk),
        {"name": "Look", "code": "GLU", "kind": "text", "position": 20},
    )
    assert "already uses this code" in page.content.decode()
    page = client.post(
        url("result-field-create", glucose.pk),
        {"name": "Ratio", "code": "RATIO", "kind": "numeric", "position": 20, "decimals": 7},
    )
    assert page.context["form"].errors == {"decimals": ["Give a whole number from 0 to 6."]}
    assert glucose.fields.count() == 1


def test_editing_a_field_keeps_its_code_and_type(client, keeper, glucose):
    client.force_login(keeper)
    field = glucose.fields.get()
    edit = url("result-field-edit", glucose.pk, field.pk)
    form = client.get(edit).context["form"]
    assert not {"code", "kind", "choices"} & set(form.fields)
    data = {
        "name": "Glucose",
        "position": 10,
        "unit": field.unit_id,
        "decimals": 2,
        "is_active": "on",
        "expected_revision": 1,
        "reason": "Two places",
        "kind": "text",
    }
    assert client.post(edit, data).status_code == 302
    field.refresh_from_db()
    assert (field.kind, field.decimals, field.revision) == ("numeric", 2, 2)
    # The same form again was drawn from the earlier revision.
    page = client.post(edit, {**data, "decimals": 3})
    assert "This result field changed." in page.content.decode()
    shown = client.get(url("clinical-test-detail", glucose.pk)).content.decode()
    for text in ("Result field GLU changed", "Two places", "Version 3"):
        assert text in shown


def test_a_field_is_reached_through_its_own_test_only(client, keeper, glucose):
    other = clinical_tests.create_test(
        actor=keeper,
        code="OTHER",
        name="Other",
        section=glucose.section,
        specimen_types=glucose.specimen_types.all(),
    )
    client.force_login(keeper)
    field = glucose.fields.get()
    assert client.get(url("result-field-edit", other.pk, field.pk)).status_code == 404
    assert client.get(url("clinical-test-version", glucose.pk, 9)).status_code == 404


def test_a_retired_test_sends_its_field_forms_back(client, keeper, glucose):
    clinical_tests.update_test(
        actor=keeper, test_id=glucose.pk, expected_revision=1, reason="Old", is_active=False
    )
    client.force_login(keeper)
    detail = url("clinical-test-detail", glucose.pk)
    forms = (
        url("result-field-create", glucose.pk),
        url("result-field-edit", glucose.pk, glucose.fields.get().pk),
    )
    for page in forms:
        response = client.get(page, follow=True)
        assert response.redirect_chain == [(detail, 302)]
        assert "Restore it before changing its result fields." in response.content.decode()
    shown = client.get(detail).content.decode()
    assert not any(f'href="{page}"' in shown for page in forms)


def test_a_stale_test_form_is_refused(client, keeper, glucose):
    client.force_login(keeper)
    data = {
        "name": "Glucose, fasting",
        "section": glucose.section_id,
        "specimen_types": [glucose.specimen_types.get().pk],
        "is_active": "on",
        "expected_revision": 1,
        "reason": "Named",
    }
    edit = url("clinical-test-edit", glucose.pk)
    assert client.post(edit, data).status_code == 302
    for late in ({**data, "name": "Late"}, {**data, "name": ""}):
        assert "This clinical test changed." in client.post(edit, late).content.decode()
    glucose.refresh_from_db()
    assert glucose.name == "Glucose, fasting"


def test_a_form_offers_active_entries_and_the_ones_in_use(client, keeper, glucose):
    services.update_clinical_section(
        actor=keeper,
        section_id=glucose.section_id,
        expected_revision=1,
        reason="Old",
        is_active=False,
    )
    client.force_login(keeper)
    assert "Chemistry" not in client.get(url("clinical-test-create")).content.decode()
    kept = client.get(url("clinical-test-edit", glucose.pk)).content.decode()
    assert "Chemistry, retired" in kept


def test_the_list_filters_by_section_and_status(client, reader, keeper, glucose):
    section = services.create_clinical_section(actor=keeper, code="HEME", name="Hematology")
    clinical_tests.create_test(
        actor=keeper,
        code="HGB",
        name="Hemoglobin",
        section=section,
        specimen_types=glucose.specimen_types.all(),
    )
    client.force_login(reader)

    def names(**query):
        return [
            row.name for row in client.get(url("clinical-test-list"), query).context["page_obj"]
        ]

    assert names() == ["Glucose", "Hemoglobin"]
    assert names(section=section.pk) == ["Hemoglobin"]
    assert names(sort="-section") == ["Hemoglobin", "Glucose"]
    assert names(active="no") == [] == names(section="999999")
    assert names(q="glu") == ["Glucose"]


def test_a_version_page_shows_what_was_frozen(client, reader, keeper, glucose):
    services.update_clinical_section(
        actor=keeper,
        section_id=glucose.section_id,
        expected_revision=1,
        reason="Renamed",
        name="Core laboratory",
    )
    field = glucose.fields.get()
    clinical_tests.update_field(
        actor=keeper, field_id=field.pk, expected_revision=1, reason="Finer", decimals=3
    )
    client.force_login(reader)
    earlier = client.get(url("clinical-test-version", glucose.pk, 2)).content.decode()
    assert "Earlier version" in earlier and "mmol/L, 1 decimal place\n" in earlier
    assert "Chemistry" in earlier and "Core laboratory" not in earlier
    current = client.get(url("clinical-test-version", glucose.pk, 3)).content.decode()
    assert "Current version" in current and "mmol/L, 3 decimal places" in current
    assert "Core laboratory" in current and glucose.versions.first().data_sha256 in current


def test_reading_leaves_no_history(client, reader, glucose):
    before = AuditEvent.objects.count()
    client.force_login(reader)
    for page in pages(glucose)[0]:
        client.get(page)
    assert AuditEvent.objects.count() == before


def test_lists_and_pages_do_not_query_for_each_row(
    client, reader, keeper, glucose, django_assert_max_num_queries
):
    client.force_login(reader)
    client.get(url("clinical-test-list"))
    for n in range(8):
        test = clinical_tests.create_test(
            actor=keeper,
            code=f"T{n}",
            name=f"Test {n}",
            section=glucose.section,
            specimen_types=glucose.specimen_types.all(),
        )
        clinical_tests.add_field(
            actor=keeper, test_id=glucose.pk, code=f"F{n}", name=f"F {n}", kind="text"
        )
        assert test.pk
    with django_assert_max_num_queries(25):
        client.get(url("clinical-test-list"))
    with django_assert_max_num_queries(25):
        client.get(url("clinical-test-detail", glucose.pk))
