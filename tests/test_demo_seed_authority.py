"""Demo seed ownership, baseline records and published permissions."""

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.models import User
from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY
from cases.models import Case
from catalog.models import GynecologyAuthority, GynecologyChoice
from clients.models import Client, ClientContact, ClientSite
from clients.services import set_portal_access
from core import demo
from core.management.commands import reset_demo, seed_demo
from core.models import Announcement, Lab
from cytology.models import RescreenPolicy

pytestmark = pytest.mark.django_db

SHARED = "Synthetic-shared-fixture"


def check():
    reset_demo.Command()._require_demo_laboratory()


@pytest.fixture
def demo_env(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "Synthetic-private-fixture")


def refused_announcement(captured_name):
    with pytest.raises(CommandError, match="REFUSING TO PUBLISH") as refused:
        call_command("seed_demo", announce_accounts=True, verbosity=0)
    assert not Announcement.objects.exists()
    assert captured_name in str(refused.value)
    return str(refused.value)


# the seal needs an empty start


def test_seed_cannot_turn_unrelated_accounts_into_reset_eligible_data(demo_env, capsys):
    account = User.objects.create_user("unrelated_fixture", email="fixture@example.invalid")
    assert not Lab.objects.exists()
    with pytest.raises(CommandError):
        check()
    call_command("seed_demo", verbosity=0)
    assert "without its seal" in capsys.readouterr().err
    assert User.objects.filter(pk=account.pk).exists()
    assert not demo.is_sealed(Lab.objects.get())
    with pytest.raises(CommandError, match="not created by the demonstration seed"):
        check()
    with pytest.raises(CommandError, match="not created by the demonstration seed"):
        call_command("seed_demo", announce_accounts=True, verbosity=0)


def test_seed_on_other_leftover_records_is_not_sealed(demo_env):
    Group.objects.create(name="synthetic-leftover-group")
    call_command("seed_demo", verbosity=0)
    assert not demo.is_sealed(Lab.objects.get())
    assert Case.objects.count() == 21
    assert not GynecologyChoice.objects.exists() and not GynecologyAuthority.objects.exists()
    assert not User.objects.filter(user_permissions__codename="supervise_cytology").exists()
    assert not User.objects.filter(user_permissions__codename=RESCREEN_CYTOLOGY_CAPABILITY).exists()
    assert not RescreenPolicy.objects.exists()


def test_seed_on_an_empty_database_is_sealed_and_says_nothing(demo_env, capsys):
    call_command("seed_demo", verbosity=0)
    assert demo.is_sealed(Lab.objects.get())
    assert capsys.readouterr().err == ""
    check()


# starter rows count only as the migration made them


def test_this_release_has_no_migration_starter_rows():
    assert demo.migration_starters() == ()
    assert demo.nonempty_tables() == []


@pytest.fixture
def starter(monkeypatch):
    """A starter row, as a migration that created one would have left it."""
    row = Client(name="Synthetic starter", account_number="STARTER")
    monkeypatch.setattr(
        demo,
        "migration_starters",
        lambda: (Client(name="Synthetic starter", account_number="STARTER"),),
    )
    row.save()
    return row


def test_a_starter_row_as_the_migration_made_it_counts_as_empty(starter):
    assert demo.nonempty_tables() == []
    check()


def test_a_changed_starter_row_is_business_data(starter):
    Client.objects.filter(pk=starter.pk).update(name="Synthetic renamed")
    assert demo.nonempty_tables() == ["clients_client"]
    with pytest.raises(CommandError, match="clients_client"):
        check()


def test_an_extra_row_beside_the_starter_is_business_data(starter):
    Client.objects.create(name="Synthetic added", account_number="ADDED")
    assert demo.nonempty_tables() == ["clients_client"]


def test_removed_starter_rows_still_count_as_empty(starter):
    Client.objects.all().delete()
    assert demo.nonempty_tables() == []


# everything that decides what an announced account can read


def test_announcement_checks_advertised_portal_sites(demo_env):
    call_command("seed_demo", verbosity=0)
    user = User.objects.get(username="demo_client_site")
    grant = user.portal_access
    set_portal_access(
        actor=User.objects.get(username="demo_admin"),
        user_id=user.pk,
        expected_client_id=user.client_id,
        expected_revision=grant.revision,
        contact=grant.contact,
        whole_organization=True,
        reason="Synthetic scope change",
    )
    message = refused_announcement("demo_client_site")
    assert "portal" in message


def test_announcement_checks_another_site_and_contact(demo_env):
    call_command("seed_demo", verbosity=0)
    user = User.objects.get(username="demo_client_site")
    grant = user.portal_access
    others = ClientSite.objects.filter(client_id=user.client_id).exclude(
        pk__in=grant.sites.values("pk")
    )
    contact = (
        ClientContact.objects.filter(client_id=user.client_id).exclude(pk=grant.contact_id).first()
    )
    assert others.exists() and contact is not None
    set_portal_access(
        actor=User.objects.get(username="demo_admin"),
        user_id=user.pk,
        expected_client_id=user.client_id,
        expected_revision=grant.revision,
        contact=contact,
        whole_organization=False,
        sites=[*grant.sites.all(), others.first()],
        reason="Synthetic scope change",
    )
    refused_announcement("demo_client_site")


def test_announcement_checks_a_staff_account_given_another_role(demo_env):
    call_command("seed_demo", verbosity=0)
    user = User.objects.get(username="demo_histotechnologist")
    user.groups.add(Group.objects.get(name="client_services"))
    message = refused_announcement("demo_histotechnologist")
    assert "client_services" in message


def test_announced_authority_is_derived_from_the_seed():
    site = seed_demo.seeded_authority("demo_client_site")
    assert site["portal"] == ("EXCH", "surgery@hospital.example.invalid", frozenset({"SURG"}))
    assert site["roles"] == set() and site["capabilities"] == set()
    assert seed_demo.seeded_authority("demo_client")["portal"] == (
        "EXDERM",
        "manager@derm.example.invalid",
        None,
    )
    assert seed_demo.seeded_authority("demo_histotechnologist") == {
        "roles": {"histotechnologist"},
        "capabilities": {"record_clinical_results", "view_patient_information"},
        "gynecologic release": False,
        "portal": None,
    }
    assert seed_demo.seeded_authority("demo_supervisor")["roles"] == {"supervisor"}
    # The seed grants patient information to every staff account but billing's, emergency access
    # to billing's, sign-out and cytology supervision to the pathologist's, and access review and
    # gynecologic rescreening, disposal authorization and reviewing clinical results to the
    # supervisor's, and recording them to the histotechnologist's. Portal accounts get none of
    # these.
    holders = {f"demo_{role}" for role in seed_demo.PATIENT_INFORMATION_ROLES}
    assert "demo_billing" not in holders and "demo_supervisor" in holders
    for name, _ in seed_demo.ANNOUNCED_ACCOUNTS:
        expected = {"view_patient_information"} if name in holders else set()
        if name == "demo_billing":
            expected = {"use_emergency_access"}
        if name == "demo_pathologist":
            expected.update(("sign_out_cases", "supervise_cytology"))
        if name == "demo_supervisor":
            expected.update(
                (
                    "review_access_records",
                    "rescreen_gynecologic_cytology",
                    "authorize_disposal",
                    "review_clinical_results",
                )
            )
        if name == "demo_histotechnologist":
            expected.add("record_clinical_results")
        assert seed_demo.seeded_authority(name)["capabilities"] == expected
        assert seed_demo.seeded_authority(name)["gynecologic release"] == (
            name == "demo_cytotechnologist"
        )


def test_announced_reach_is_derived_from_the_seed(demo_env):
    call_command("seed_demo", verbosity=0)
    for name in ("demo_supervisor", "demo_client_services"):
        assert seed_demo.seeded_reach(name) == {"manages client organizations": True}
    for name in (
        "demo_pathologist",
        "demo_pathologists_assistant",
        "demo_histotechnologist",
        "demo_cytotechnologist",
        "demo_billing",
    ):
        assert seed_demo.seeded_reach(name) == {"manages client organizations": False}
    assert seed_demo.seeded_reach("demo_client_site") == {
        "organizations": {"EXCH"},
        "sites": frozenset({"SURG"}),
    }
    # A whole-organization grant reaches every active site of its organization.
    assert seed_demo.seeded_reach("demo_client") == {
        "organizations": {"EXDERM"},
        "sites": frozenset({"MAIN", "NORTH"}),
    }


def test_the_clean_seed_holds_exactly_what_it_announces(demo_env):
    call_command("seed_demo", announce_accounts=True, verbosity=0)
    for name, _ in seed_demo.ANNOUNCED_ACCOUNTS:
        user = User.objects.get(username=name)
        assert seed_demo.held_authority(user) == seed_demo.seeded_authority(name)
    assert Announcement.objects.exists()
