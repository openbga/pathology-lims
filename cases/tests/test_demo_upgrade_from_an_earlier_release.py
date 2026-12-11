"""A demonstration seeded by the release before example identities (770f68c, the actual seed
from Git), upgraded, then corrected by a visitor through the service: the seeds run again add no
work to its cases, and the reset seeds the examples again with their own identity (review CC-16,
the independent review's reproduction, adopted). Needs that commit in the clone (a shallow
checkout skips it) and DATABASE_URL. Synthetic data only."""

import os
import subprocess
import sys
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts.models import User
from cases.models import Case, CaseCorrection
from cases.tests import issued
from cases.tests.conftest import PASSWORD
from cases.tests.test_corrections import details_of
from emergency.models import EmergencyUse
from histology.models import Grossing, Slide
from signout.models import Assignment

PREDECESSOR = "770f68c"
MAIN = [("cases", "0002_case_database_rules"), ("emergency", "0002_database_rules")]
CANDIDATE = [("cases", "0003_corrections"), ("emergency", "0003_end_when_case_left")]

# Source comes from Git in memory. Django can still discover its installed apps and the
# management command names at their usual paths. The project's imported Python modules use
# the archived bytes. The unchanged image assets come from the assigned worktree.
OLD_SEED = """
import importlib.machinery as machinery
import io, os, subprocess, tarfile
from pathlib import Path
root = Path.cwd()
commit = os.environ['SEED_COMMIT']
packed = subprocess.check_output(['git','archive','--format=tar',commit,'--','*.py'])
with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
    source = {entry.name: archive.extractfile(entry).read() for entry in archive if entry.isfile()}
original = machinery.SourceFileLoader.get_code
def code(loader, fullname):
    path = Path(loader.get_filename(fullname))
    if path.is_relative_to(root):
        key = path.relative_to(root).as_posix()
        if key in source:
            return compile(source[key], str(path), 'exec', dont_inherit=True)
        if key.split('/')[0] in {s.split('/')[0] for s in source}:
            raise ImportError('Module is absent from the requested commit: ' + key)
    return original(loader, fullname)
machinery.SourceFileLoader.get_code = code
import django
django.setup()
from django.db import connection
assert connection.settings_dict['NAME'] == os.environ['SEED_DATABASE']
from django.core.management import call_command
from django.test import override_settings
from io import StringIO
from cases.models import Case
assert 'cancelled_at' not in [f.name for f in Case._meta.fields]
with override_settings(STORAGES={'default':{'BACKEND':'django.core.files.storage.InMemoryStorage'},
                       'staticfiles': {
                            'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'}}):
    call_command('seed_demo', verbosity=0, stdout=StringIO(), stderr=StringIO())
assert Case.objects.filter(is_demonstration=True).count() > 5
"""


def migrate(target):
    MigrationExecutor(connection).migrate(target)


def command(cmd, **kwargs):
    call_command(cmd, verbosity=0, stdout=StringIO(), stderr=StringIO(), **kwargs)


def before_work(case):
    return (
        Grossing.objects.filter(part__case=case).count(),
        Slide.objects.filter(part__case=case).count(),
        Assignment.objects.filter(case=case).count(),
        EmergencyUse.objects.filter(case=case).count(),
    )


@pytest.mark.django_db(transaction=True)
def test_predecessor_demo_upgrade_reseed_and_reset(monkeypatch, settings):
    if "DATABASE_URL" not in os.environ:
        pytest.skip("The earlier release's seed runs against DATABASE_URL.")
    found = subprocess.run(
        ["git", "cat-file", "-e", PREDECESSOR + "^{commit}"], capture_output=True, check=False
    )
    if found.returncode:
        pytest.skip(f"{PREDECESSOR} is not in this clone (a shallow checkout).")
    database = connection.settings_dict["NAME"]
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", PASSWORD + "-admin")
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    try:
        migrate(MAIN)
        env = os.environ.copy()
        env.update(
            DATABASE_URL=env["DATABASE_URL"].rsplit("/", 1)[0] + "/" + database,
            DJANGO_SETTINGS_MODULE="config.settings",
            SEED_DATABASE=database,
            SEED_COMMIT=PREDECESSOR,
        )
        env.pop("TEST_DATABASE_NAME", None)
        result = subprocess.run(
            [sys.executable, "-c", OLD_SEED], env=env, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr.splitlines()[-2:]
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, number, submission_id FROM cases_case ORDER BY id")
            baseline = cursor.fetchall()
        assert baseline and all(row[2].version == 4 for row in baseline)
        for target in (CANDIDATE, MAIN, CANDIDATE):
            migrate(target)
            with connection.cursor() as cursor:
                cursor.execute("SELECT id, number, submission_id FROM cases_case ORDER BY id")
                assert cursor.fetchall() == baseline
        assert not CaseCorrection.objects.exists()
        actor = User.objects.get(username="demo_client_services")
        original, waiting = (
            Case.objects.get(submitter_reference="DEMO-REQ-" + n) for n in ("003", "006")
        )
        for case, reference in ((original, "VISITOR-REPLACEMENT"), (waiting, "DEMO-REQ-003")):
            issued.correct_case(
                actor=actor,
                case_id=case.pk,
                expected_revision=case.revision,
                expected_patient=case.patient_id,
                reason="Checked synthetic requisition.",
                **details_of(case, submitter_reference=reference),
            )
        previous = before_work(waiting)
        assert previous == (0, 0, 0, 0)
        command("seed_demo")
        first = before_work(waiting)
        command("seed_demo")
        second = before_work(waiting)
        command("reset_demo", interactive=False)
        assert CaseCorrection.objects.filter(kind="cancel").exists()
        assert all(v.version == 5 for v in Case.objects.values_list("submission_id", flat=True))
        assert first == second == previous, (previous, first, second)
    finally:
        migrate(CANDIDATE)
