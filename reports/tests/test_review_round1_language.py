"""Print an invented name on a renderer with the font families shipped in the image (review round 1,
SO01): a character no font can draw refuses the sign-out, naming the field and never the value,
and none of the renderer's messages reaches the application's log."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from django.db import connection

from patients.services import update_patient
from reports.models import ReportVersion


@pytest.mark.django_db(transaction=True)
def test_an_unprintable_name_cannot_be_logged_or_issued(
    tmp_path, renderer, drafted, signer, supervisor
):
    # The workstation has extra system faces. Make the child's Fontconfig inventory match
    # the deployment families. core.pdf supplies Overpass itself. Include DejaVu if installed.
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    if shutil.which("fc-list"):
        installed = subprocess.check_output(
            ["fc-list", "-f", "%{file}\\n", "DejaVu Sans"], text=True
        ).splitlines()
        for i, name in enumerate(sorted(set(installed))):
            path = Path(name)
            if path.is_file():
                (fonts / f"{i}{path.suffix}").symlink_to(path)
    config = tmp_path / "fonts.conf"
    config.write_text(
        f"<fontconfig><dir>{escape(str(fonts))}</dir>"
        f"<cachedir>{escape(str(tmp_path / 'cache'))}</cachedir></fontconfig>"
    )
    # Common CJK ideographs that neither shipped family contains, in an invented combination.
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        family_name="山森",
        reason="Synthetic name correction.",
    )
    script = r"""
import io, json, logging, sys
import django
django.setup()
from django.core.exceptions import ValidationError
from django.db import connection
from accounts.models import User
from cases.models import Case
from reports.tests.conftest import sign
database = connection.creation._get_test_db_name()
assert database.startswith('test_') and database == sys.argv[3]
connection.close()
connection.settings_dict['NAME'] = database
stream = io.StringIO()
handler = logging.StreamHandler(stream)
handler.setLevel(logging.WARNING)
logging.getLogger().addHandler(handler)
value = '山森'
said = ''
try:
    sign(User.objects.get(pk=int(sys.argv[1])), Case.objects.get(pk=int(sys.argv[2])))
    issued = True
except ValidationError as exc:
    assert exc.code == "unprintable", exc.code
    said = ' '.join(exc.messages)
    issued = False
print(json.dumps({'issued': issued, 'marked_characters_logged': [
    f'U+{ord(char):04X}' for char in value if char in stream.getvalue() or char in said
], 'names_the_field': "the patient's name" in said,
    'logged': 'pdf.renderer_messages glyph=' in stream.getvalue()}))
"""
    database = connection.settings_dict["NAME"]
    assert database.startswith("test_")
    completed = subprocess.run(
        [sys.executable, "-c", script, str(signer.pk), str(drafted.pk), database],
        env={
            **os.environ,
            "FONTCONFIG_FILE": str(config),
            "XDG_CACHE_HOME": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.splitlines()[-4:]
    actual = json.loads(completed.stdout.splitlines()[-1])
    assert ReportVersion.objects.filter(report__case=drafted).exists() == actual["issued"]
    assert actual == {
        "issued": False,
        "marked_characters_logged": [],
        "names_the_field": True,
        "logged": True,
    }, actual
