"""The database rules of clinicians (migration 0004) and the locks of the clinician services
against a real PostgreSQL with two connections. Synthetic data only."""

import random
import threading

import pytest
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, connections, transaction

from clients.clinicians import (
    DuplicateIdentifier,
    add_affiliation,
    add_identifier,
    create_clinician,
    create_scheme,
    update_affiliation,
    update_clinician,
    update_identifier,
    update_scheme,
)
from clients.models import (
    ClientSite,
    Clinician,
    ClinicianAffiliation,
    ClinicianIdentifier,
    IdentifierScheme,
)
from clients.setup import load_starter_schemes
from core.models import AuditEvent

from .clinician_support import make_scheme, make_site, record_clinician

# --- Triggers: refused whatever path makes the change ------------------------------------------


@pytest.fixture
def world(make_user, clinic, hospital):
    keeper = make_user("fixture-keeper", "client_services")
    scheme = make_scheme("CLIENT", "Client's own number")
    site = make_site(clinic, "MAIN", "Main Office")
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    link = add_affiliation(
        actor=keeper, clinician_id=clinician.pk, client_id=clinic.pk, site_id=site.pk
    )
    return {
        "keeper": keeper,
        "scheme": scheme,
        "site": site,
        "clinician": clinician,
        "identifier": clinician.identifiers.get(),
        "link": link,
    }


def refused(sql, params=(), message=""):
    """A statement the database refuses (inside a savepoint, so the test goes on)."""
    with pytest.raises(IntegrityError, match=message):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)


def refused_update(queryset, message, **changes):
    with pytest.raises(IntegrityError, match=message):
        with transaction.atomic():
            queryset.update(**changes)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "table",
    [
        "clients_clinician",
        "clients_clinicianidentifier",
        "clients_clinicianaffiliation",
        "clients_identifierscheme",
    ],
)
def test_no_row_of_the_four_tables_is_deleted(world, table):
    refused(f"DELETE FROM {table}", message="never deleted")
    assert Clinician.objects.count() == 1 and IdentifierScheme.objects.count() == 1
    assert ClinicianIdentifier.objects.count() == 1 and ClinicianAffiliation.objects.count() == 2


@pytest.mark.django_db
def test_queryset_deletes_are_refused_too(world):
    for queryset in (
        ClinicianIdentifier.objects.all(),
        ClinicianAffiliation.objects.all(),
    ):
        with pytest.raises(IntegrityError, match="never deleted"):
            with transaction.atomic():
                queryset.delete()
    refused(
        "DELETE FROM clients_clinicianaffiliation WHERE id = %s",
        [world["link"].pk],
        "never deleted",
    )


@pytest.mark.django_db
def test_an_identifier_keeps_its_clinician_scheme_and_value(world, clinic):
    identifier = world["identifier"]
    other_clinician = record_clinician(world["keeper"], clinic, "Example-Other")
    other_scheme = make_scheme("NPN", "National provider number")
    rows = ClinicianIdentifier.objects.filter(pk=identifier.pk)
    refused_update(rows, "keeps its clinician, scheme and value", value="D-08")
    refused_update(rows, "keeps its clinician, scheme and value", scheme=other_scheme)
    refused_update(rows, "keeps its clinician, scheme and value", clinician=other_clinician)
    refused(
        "UPDATE clients_clinicianidentifier SET value = 'D-09' WHERE id = %s",
        [identifier.pk],
        "keeps its clinician, scheme and value",
    )
    refused(
        "UPDATE clients_clinicianidentifier SET id = id + 1000 WHERE id = %s",
        [identifier.pk],
        "keeps its id",
    )
    identifier.refresh_from_db()
    assert (identifier.value, identifier.scheme, identifier.clinician) == (
        "D-07",
        world["scheme"],
        world["clinician"],
    )
    # What may change: its status, revision and (rewritten from the value) key.
    assert rows.update(is_active=False, revision=2) == 1
    assert rows.update(value="D-07") == 1  # the same value is no change


@pytest.mark.django_db
def test_an_organization_link_keeps_its_clinician_organization_and_site(world, hospital):
    link = world["link"]
    other = record_clinician(world["keeper"], hospital, "Example-Other")
    rows = ClinicianAffiliation.objects.filter(pk=link.pk)
    message = "keeps its id, clinician, organization and site"
    refused_update(rows, message, client=hospital)
    refused_update(rows, message, site=None)
    refused_update(rows, message, clinician=other)
    refused(
        "UPDATE clients_clinicianaffiliation SET site_id = NULL WHERE id = %s", [link.pk], message
    )
    refused(
        "UPDATE clients_clinicianaffiliation SET id = id + 1000 WHERE id = %s", [link.pk], message
    )
    link.refresh_from_db()
    assert (link.client, link.site) == (
        world["clinician"].affiliations.first().client,
        world["site"],
    )
    assert rows.update(is_active=False, revision=2) == 1


@pytest.mark.django_db
def test_a_scheme_keeps_its_id_kind_and_code(world):
    rows = IdentifierScheme.objects.filter(pk=world["scheme"].pk)
    refused_update(rows, "keeps its id, kind and code", code="OTHER")
    refused_update(rows, "keeps its id, kind and code", kind="patient")
    refused(
        "UPDATE clients_identifierscheme SET code = 'ZZZ' WHERE id = %s",
        [world["scheme"].pk],
        "keeps its id, kind and code",
    )
    refused(
        "UPDATE clients_identifierscheme SET id = id + 1000 WHERE id = %s",
        [world["scheme"].pk],
        "keeps its id, kind and code",
    )
    assert world["scheme"].code == "CLIENT"
    assert IdentifierScheme.objects.get().code == "CLIENT"
    assert rows.update(name="Renamed", is_active=False, revision=2) == 1


@pytest.mark.django_db
def test_a_clinician_keeps_its_id(world):
    refused(
        "UPDATE clients_clinician SET id = id + 1000 WHERE id = %s",
        [world["clinician"].pk],
        "keeps its id",
    )
    assert Clinician.objects.filter(pk=world["clinician"].pk).update(notes="Still allowed") == 1


@pytest.mark.django_db
def test_a_link_to_a_site_of_another_organization_is_refused(world, clinic, hospital):
    foreign_site = make_site(hospital, "SURG", "Hospital Surgery")
    clinician = world["clinician"]
    new = Clinician.objects.create(family_name="Example-New")
    with pytest.raises(IntegrityError, match="one of its organization's sites"):
        with transaction.atomic():
            ClinicianAffiliation.objects.bulk_create(
                [ClinicianAffiliation(clinician=new, client=clinic, site=foreign_site)]
            )
    refused(
        "INSERT INTO clients_clinicianaffiliation "
        "(clinician_id, client_id, site_id, is_active, revision, created_at) "
        "VALUES (%s, %s, %s, true, 1, now())",
        [clinician.pk, clinic.pk, foreign_site.pk],
        "one of its organization's sites",
    )
    # Its own site, and no site, are accepted.
    own = ClinicianAffiliation.objects.create(clinician=new, client=hospital, site=foreign_site)
    whole = ClinicianAffiliation.objects.create(clinician=new, client=clinic)
    assert own.pk and whole.pk


@pytest.mark.django_db
def test_a_site_clinicians_are_linked_to_stays_with_its_organization(world, hospital):
    sites = ClientSite.objects.filter(pk=world["site"].pk)
    refused_update(sites, "stays with its organization", client=hospital)
    refused(
        "UPDATE clients_clientsite SET client_id = %s WHERE id = %s",
        [hospital.pk, world["site"].pk],
        "stays with its organization",
    )
    assert ClientSite.objects.get(pk=world["site"].pk).client_id == world["link"].client_id
    # A site nobody is linked to can still move, and a linked one can still be edited.
    free = make_site(world["link"].client, "FREE", "Free Site")
    assert ClientSite.objects.filter(pk=free.pk).update(client=hospital) == 1
    assert sites.update(name="Renamed Office") == 1


@pytest.mark.django_db
def test_the_site_rule_does_not_stop_a_link_that_ended(world, hospital):
    """A link that ended still names its site: the site stays with its organization."""
    ClinicianAffiliation.objects.filter(pk=world["link"].pk).update(is_active=False)
    refused_update(
        ClientSite.objects.filter(pk=world["site"].pk),
        "stays with its organization",
        client=hospital,
    )


# --- Concurrency against PostgreSQL ------------------------------------------------------------

LOCK_WAIT = "20s"  # a thread that waits longer than this has deadlocked or lost its lock


class Worker:
    """Runs `work` on its own thread and its own connection; `outcome` is its return value or the
    exception it raised."""

    def __init__(self, work):
        self.outcome = None
        self.thread = threading.Thread(target=self._run, args=(work,), daemon=True)

    def _run(self, work):
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SET lock_timeout = '{LOCK_WAIT}'")
            self.outcome = work()
        except BaseException as exc:  # noqa: BLE001 - the test reads what the thread raised
            self.outcome = exc
        finally:
            connections.close_all()

    def start(self):
        self.thread.start()
        return self

    def join(self, timeout=30):
        self.thread.join(timeout)
        assert not self.thread.is_alive(), "a thread is still running: a deadlock or a lost lock"
        return self.outcome


def waiting(worker, seconds=1.0):
    """Whether `worker` is still blocked after `seconds`."""
    worker.thread.join(seconds)
    return worker.thread.is_alive()


@pytest.fixture
def shared(make_user, clinic, hospital):
    keepers = [make_user(f"cc-keeper-{n}", "client_services") for n in range(4)]
    supervisor = make_user("cc-super", "supervisor")
    scheme = make_scheme("CLIENT", "Client's own number")
    return {"keepers": keepers, "supervisor": supervisor, "scheme": scheme}


def holding(work, started, release):
    """`work` run inside an outer transaction that stays open until `release` is set, so what it
    locked is held while another connection tries."""

    def run():
        with transaction.atomic():
            result = work()
            started.set()
            release.wait(timeout=30)
        return result

    return run


@pytest.mark.django_db(transaction=True)
def test_two_connections_giving_one_identifier_to_two_clinicians_save_exactly_one(shared, clinic):
    first_keeper, second_keeper = shared["keepers"][:2]
    scheme = shared["scheme"]
    pairs = [
        (
            record_clinician(first_keeper, clinic, f"Example-A{n}"),
            record_clinician(first_keeper, clinic, f"Example-B{n}"),
        )
        for n in range(6)
    ]
    for number, (one, two) in enumerate(pairs):
        barrier = threading.Barrier(2)

        def add(actor, clinician, number=number, barrier=barrier):
            def work():
                barrier.wait(timeout=10)
                try:
                    add_identifier(
                        actor=actor, clinician_id=clinician.pk, scheme=scheme, value=f"R-{number}"
                    )
                except DuplicateIdentifier:
                    return "duplicate"
                return "saved"

            return work

        workers = [
            Worker(add(first_keeper, one)).start(),
            Worker(add(second_keeper, two)).start(),
        ]
        outcomes = sorted(worker.join() for worker in workers)
        assert outcomes == ["duplicate", "saved"], (number, outcomes)
        assert ClinicianIdentifier.objects.filter(value=f"R-{number}").count() == 1


@pytest.mark.django_db(transaction=True)
def test_an_identifier_being_added_is_seen_by_the_other_connection_once_it_commits(shared, clinic):
    first_keeper, second_keeper = shared["keepers"][:2]
    scheme = shared["scheme"]
    one = record_clinician(first_keeper, clinic, "Example-A")
    two = record_clinician(first_keeper, clinic, "Example-B")
    started, release = threading.Event(), threading.Event()
    adder = Worker(
        holding(
            lambda: add_identifier(
                actor=first_keeper, clinician_id=one.pk, scheme=scheme, value="D-07"
            ),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    rival = Worker(
        lambda: add_identifier(
            actor=second_keeper, clinician_id=two.pk, scheme=scheme, value="d 07"
        )
    ).start()
    assert waiting(rival)  # it waits for the identifier lock, and decides after the commit
    release.set()
    adder.join()
    assert isinstance(rival.join(), DuplicateIdentifier)
    assert not two.identifiers.exists() and one.identifiers.count() == 1


@pytest.mark.django_db(transaction=True)
def test_retiring_a_scheme_waits_for_an_identifier_being_added_under_it(shared, clinic):
    keeper, supervisor, scheme = shared["keepers"][0], shared["supervisor"], shared["scheme"]
    clinician = record_clinician(keeper, clinic)
    started, release = threading.Event(), threading.Event()
    adder = Worker(
        holding(
            lambda: add_identifier(
                actor=keeper, clinician_id=clinician.pk, scheme=scheme, value="D-07"
            ),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    retirer = Worker(
        lambda: update_scheme(
            actor=supervisor,
            scheme_id=scheme.pk,
            expected_revision=1,
            reason="Retired",
            is_active=False,
        )
    ).start()
    assert waiting(retirer)
    release.set()
    adder.join()
    assert not isinstance(retirer.join(), BaseException)
    assert clinician.identifiers.count() == 1  # the add came first, the retirement then succeeded
    assert not IdentifierScheme.objects.get(pk=scheme.pk).is_active


@pytest.mark.django_db(transaction=True)
def test_an_identifier_added_after_a_scheme_is_being_retired_is_refused(shared, clinic):
    keeper, supervisor, scheme = shared["keepers"][0], shared["supervisor"], shared["scheme"]
    clinician = record_clinician(keeper, clinic)
    started, release = threading.Event(), threading.Event()
    retirer = Worker(
        holding(
            lambda: update_scheme(
                actor=supervisor,
                scheme_id=scheme.pk,
                expected_revision=1,
                reason="Retired",
                is_active=False,
            ),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    adder = Worker(
        lambda: add_identifier(actor=keeper, clinician_id=clinician.pk, scheme=scheme, value="D-07")
    ).start()
    assert waiting(adder)
    release.set()
    retirer.join()
    refusal = adder.join()
    assert isinstance(refusal, ValidationError) and "scheme" in refusal.message_dict
    assert not clinician.identifiers.exists()


@pytest.mark.django_db(transaction=True)
def test_retiring_a_scheme_while_an_identifier_is_added_gives_one_of_the_two_orders(shared, clinic):
    keeper, supervisor = shared["keepers"][0], shared["supervisor"]
    for number in range(6):
        scheme = make_scheme(f"S{number}", f"Scheme {number}")
        clinician = record_clinician(keeper, clinic, f"Example-Race{number}")
        barrier = threading.Barrier(2)

        def add(barrier=barrier, clinician=clinician, scheme=scheme):
            barrier.wait(timeout=10)
            try:
                add_identifier(actor=keeper, clinician_id=clinician.pk, scheme=scheme, value="X-1")
            except ValidationError:
                return "refused"
            return "saved"

        def retire(barrier=barrier, scheme=scheme):
            barrier.wait(timeout=10)
            update_scheme(
                actor=supervisor,
                scheme_id=scheme.pk,
                expected_revision=1,
                reason="Retired",
                is_active=False,
            )
            return "retired"

        adder, retirer = Worker(add).start(), Worker(retire).start()
        added, retired = adder.join(), retirer.join()
        assert retired == "retired", (number, retired)  # the retirement is never the one refused
        assert added in ("saved", "refused")
        assert clinician.identifiers.count() == (1 if added == "saved" else 0)
        assert not IdentifierScheme.objects.get(pk=scheme.pk).is_active


@pytest.mark.django_db(transaction=True)
def test_deactivating_a_clinician_waits_for_an_organization_being_added(shared, clinic, hospital):
    keeper = shared["keepers"][0]
    clinician = record_clinician(keeper, clinic)
    started, release = threading.Event(), threading.Event()
    adder = Worker(
        holding(
            lambda: add_affiliation(actor=keeper, clinician_id=clinician.pk, client_id=hospital.pk),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    other = shared["keepers"][1]
    deactivator = Worker(
        lambda: update_clinician(
            actor=other,
            clinician_id=clinician.pk,
            expected_revision=1,
            reason="Left",
            is_active=False,
        )
    ).start()
    assert waiting(deactivator)
    release.set()
    adder.join()
    assert not isinstance(deactivator.join(), BaseException)
    assert clinician.affiliations.count() == 2 and not Clinician.objects.get().is_active


@pytest.mark.django_db(transaction=True)
def test_ordinary_operations_from_four_connections_never_deadlock(shared, clinic, hospital):
    keepers, supervisor = shared["keepers"], shared["supervisor"]
    schemes = [shared["scheme"], make_scheme("NPN", "National provider number")]
    sites = [make_site(clinic, "MAIN", "Main Office"), make_site(hospital, "SURG", "Surgery")]
    pool = [record_clinician(keepers[0], clinic, f"Example-Pool{n}") for n in range(4)]
    values = ["V-1", "V-2", "v 3"]
    ordinary = (ValidationError, PermissionDenied, ObjectDoesNotExist)

    def confirmed(call):
        try:
            return call()
        except DuplicateIdentifier as notice:
            return call(confirm_duplicates=True, confirmation=notice.confirmation)

    def operate(actor, rng):
        clinician = rng.choice(pool)
        scheme = rng.choice(schemes)
        choice = rng.randrange(8)
        if choice == 0:
            confirmed(
                lambda **c: add_identifier(
                    actor=actor,
                    clinician_id=clinician.pk,
                    scheme=scheme,
                    value=rng.choice(values),
                    **c,
                )
            )
        elif choice == 1:
            found = ClinicianIdentifier.objects.filter(clinician=clinician).order_by("?").first()
            if found:
                confirmed(
                    lambda **c: update_identifier(
                        actor=actor,
                        identifier_id=found.pk,
                        expected_revision=found.revision,
                        reason="Toggle",
                        is_active=not found.is_active,
                        **c,
                    )
                )
        elif choice == 2:
            current = Clinician.objects.get(pk=clinician.pk)
            confirmed(
                lambda **c: update_clinician(
                    actor=actor,
                    clinician_id=current.pk,
                    expected_revision=current.revision,
                    reason="Toggle",
                    is_active=not current.is_active,
                    **c,
                )
            )
        elif choice == 3:
            site = rng.choice(sites)
            add_affiliation(
                actor=actor,
                clinician_id=clinician.pk,
                client_id=site.client_id,
                site_id=rng.choice([site.pk, None]),
            )
        elif choice == 4:
            link = ClinicianAffiliation.objects.filter(clinician=clinician).order_by("?").first()
            if link:
                update_affiliation(
                    actor=actor,
                    affiliation_id=link.pk,
                    expected_revision=link.revision,
                    reason="Toggle",
                    is_active=not link.is_active,
                )
        elif choice == 5:
            current = IdentifierScheme.objects.get(pk=scheme.pk)
            update_scheme(
                actor=supervisor,
                scheme_id=current.pk,
                expected_revision=current.revision,
                reason="Toggle",
                is_active=not current.is_active,
            )
        elif choice == 6:
            confirmed(
                lambda **c: create_clinician(
                    actor=actor,
                    client_id=clinic.pk,
                    family_name=f"Example-New{rng.randrange(1000)}",
                    identifiers=[(scheme, rng.choice(values))],
                    **c,
                )
            )
        else:
            current = Clinician.objects.get(pk=clinician.pk)
            update_clinician(
                actor=actor,
                clinician_id=current.pk,
                expected_revision=current.revision,
                reason="Note",
                notes=f"Note {rng.randrange(1000)}",
            )

    barrier = threading.Barrier(len(keepers))

    def run(actor, seed):
        def work():
            rng = random.Random(seed)
            barrier.wait(timeout=10)
            for _ in range(12):
                try:
                    operate(actor, rng)
                except ordinary:
                    pass
            return "done"

        return work

    workers = [Worker(run(actor, seed)).start() for seed, actor in enumerate(keepers)]
    outcomes = [worker.join(timeout=120) for worker in workers]
    errors = [outcome for outcome in outcomes if outcome != "done"]
    assert not errors, errors
    assert not any(isinstance(outcome, DatabaseError) for outcome in outcomes)


@pytest.mark.django_db(transaction=True)
def test_a_site_link_holds_the_site_against_concurrent_changes(world):
    site = make_site(world["site"].client, "BRANCH", "Branch office")

    def try_lock():
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM clients_clientsite WHERE id = %s FOR NO KEY UPDATE NOWAIT",
                [site.pk],
            )

    with transaction.atomic():
        ClinicianAffiliation.objects.create(
            clinician=world["clinician"], client=site.client, site=site
        )
        outcome = Worker(try_lock).start().join()
        assert isinstance(outcome, DatabaseError)
        assert outcome.__cause__.sqlstate == "55P03"  # lock_not_available
    assert Worker(try_lock).start().join() is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_all_directory_writes_require_a_current_reading(world, hospital, make_user, isolation):
    keeper, clinician = world["keeper"], world["clinician"]
    supervisor = make_user("scheme-keeper", "supervisor")
    scheme, identifier, link = world["scheme"], world["identifier"], world["link"]
    change = {"reason": "Corrected", "expected_revision": 1}
    writes = [
        lambda: create_scheme(actor=supervisor, name="Another scheme", code="OTHER"),
        lambda: update_scheme(actor=supervisor, scheme_id=scheme.pk, name="Renamed", **change),
        lambda: record_clinician(keeper, hospital),
        lambda: update_clinician(
            actor=keeper, clinician_id=clinician.pk, notes="Updated", **change
        ),
        lambda: add_identifier(
            actor=keeper, clinician_id=clinician.pk, scheme=scheme, value="Other"
        ),
        lambda: update_identifier(
            actor=keeper, identifier_id=identifier.pk, is_active=False, **change
        ),
        lambda: add_affiliation(actor=keeper, clinician_id=clinician.pk, client_id=hospital.pk),
        lambda: update_affiliation(actor=keeper, affiliation_id=link.pk, is_active=False, **change),
        lambda: load_starter_schemes(actor=supervisor, reason="Setup"),
    ]
    event_count = AuditEvent.objects.count()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        for write in writes:
            with pytest.raises(ValidationError, match="READ COMMITTED"):
                write()
    assert AuditEvent.objects.count() == event_count


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("move_first", [True, False], ids=["move-first", "link-first"])
def test_site_move_and_affiliation_follow_commit_order(world, hospital, move_first):
    clinic = world["site"].client
    site = make_site(clinic, "BRANCH", "Branch office")
    clinician = world["clinician"]

    def move():
        return ClientSite.objects.filter(pk=site.pk).update(client=hospital)

    def link():
        return ClinicianAffiliation.objects.create(clinician=clinician, client=clinic, site=site)

    first, second = (move, link) if move_first else (link, move)
    with transaction.atomic():
        first()
        worker = Worker(second).start()
        assert waiting(worker)
    refused = worker.join()
    assert isinstance(refused, IntegrityError), refused
    assert refused.__cause__.sqlstate == "23514"
    site.refresh_from_db()
    assert site.client_id == (hospital.pk if move_first else clinic.pk)
    assert ClinicianAffiliation.objects.filter(site=site).exists() is not move_first


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_site_rules_require_current_reads(world, hospital, isolation):
    site = make_site(world["site"].client, "BRANCH", "Branch office")
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        with pytest.raises(IntegrityError, match="READ COMMITTED"), transaction.atomic():
            ClinicianAffiliation.objects.create(
                clinician=world["clinician"], client=site.client, site=site
            )
        with pytest.raises(IntegrityError, match="READ COMMITTED"), transaction.atomic():
            ClientSite.objects.filter(pk=site.pk).update(client=hospital)
        # Updating a label and linking to an entire organization inspect no related row.
        ClientSite.objects.filter(pk=site.pk).update(name="Branch")
        ClinicianAffiliation.objects.create(clinician=world["clinician"], client=hospital)


@pytest.mark.django_db(transaction=True)
def test_read_uncommitted_allows_a_clinician_and_site_link(world, hospital):
    site = make_site(hospital)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        clinician = create_clinician(
            actor=world["keeper"],
            client_id=hospital.pk,
            site_id=site.pk,
            family_name="Example-Branch",
        )
    assert clinician.affiliations.get().site_id == site.pk


@pytest.mark.django_db(transaction=True)
def test_a_holder_edit_waits_while_a_duplicate_notice_is_confirmed(world, hospital, make_user):
    holder, scheme = world["clinician"], world["scheme"]
    other = record_clinician(world["keeper"], hospital)
    value = world["identifier"].value
    with pytest.raises(DuplicateIdentifier) as raised:
        add_identifier(actor=world["keeper"], clinician_id=other.pk, scheme=scheme, value=value)
    editor = make_user("holder-editor", "client_services")
    with transaction.atomic():
        saved = add_identifier(
            actor=world["keeper"],
            clinician_id=other.pk,
            scheme=scheme,
            value=value,
            confirm_duplicates=True,
            confirmation=raised.value.confirmation,
        )
        worker = Worker(
            lambda: update_clinician(
                actor=editor,
                clinician_id=holder.pk,
                expected_revision=holder.revision,
                reason="Correction",
                family_name="Example-Corrected",
            )
        ).start()
        assert waiting(worker)
    changed = worker.join()
    assert isinstance(changed, Clinician) and changed.family_name == "Example-Corrected"
    assert AuditEvent.objects.get(
        action="clinician_identifier.added", object_id=str(saved.pk)
    ).after["confirmed_duplicate_of"] == [holder.pk]
