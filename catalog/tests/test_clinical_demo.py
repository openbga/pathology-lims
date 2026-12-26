"""The demonstration's clinical tests: added whole to an empty catalog, once, and never beside a
laboratory's own."""

import pytest
from django.core.management import call_command

from catalog import services
from catalog.models import (
    CaseType,
    ClinicalSection,
    ClinicalTest,
    ClinicalTestVersion,
    ReferenceInterval,
    ResultField,
    SexValue,
    Unit,
)
from core import seeding

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def catalog_only(monkeypatch, settings):
    monkeypatch.setattr(seeding, "SEED_APPS", ("clients", "catalog"))
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-pass-729!")


def saved():
    models = (
        CaseType,
        ClinicalSection,
        Unit,
        ClinicalTest,
        ResultField,
        ClinicalTestVersion,
        ReferenceInterval,
    )
    return [list(model.objects.order_by("pk").values()) for model in models]


def test_the_demonstration_has_tests_of_every_kind_once():
    call_command("seed_demo", verbosity=0)
    assert ClinicalSection.objects.count() == 6
    assert CaseType.objects.get(kind="clinical").prefix == "L"
    assert set(ResultField.objects.values_list("kind", flat=True)) == {"numeric", "choice", "text"}
    assert ClinicalTest.objects.filter(is_active=False).count() == 1
    rubella = ClinicalTest.objects.get(code="RUB-G").versions.first()
    assert rubella.sequence == 3
    intervals = ReferenceInterval.objects.all()
    assert intervals.filter(is_active=True).count() == 10
    assert intervals.filter(is_active=False).count() == 1
    assert set(intervals.values_list("sex__code", flat=True)) == {None, "F", "M"}
    assert all("Invented" in source for source in intervals.values_list("source", flat=True))
    before = saved()
    call_command("seed_demo", verbosity=0)
    assert saved() == before


def test_a_laboratory_with_its_own_lists_gets_none(monkeypatch, django_user_model):
    from catalog import seed

    with monkeypatch.context() as earlier:
        earlier.setattr(seed, "_seed_clinical", lambda *args: None)
        call_command("seed_demo", verbosity=0)
    keeper = django_user_model.objects.get(username="demo_supervisor")
    services.create_unit(actor=keeper, code="OWN", name="Our unit", symbol="u")
    call_command("seed_demo", verbosity=0)
    assert Unit.objects.get().code == "OWN"
    assert not ClinicalTest.objects.exists()


def test_a_sex_code_the_laboratory_uses_otherwise_leaves_out_its_intervals_only():
    SexValue.objects.create(code="F", name="Not stated", means_unknown=True)
    call_command("seed_demo", verbosity=0)
    assert ClinicalTest.objects.count() == 7
    active = ReferenceInterval.objects.filter(is_active=True)
    assert active.count() == 9 and not active.filter(sex__code="F").exists()
