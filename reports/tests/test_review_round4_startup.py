"""The renderer's import at start (SO17, SO19; the reviewer's entry-point checks adopted, review
round 4). Its check that an application warning naming a renderer library's path keeps its text is
not adopted: that low (SO01) is recorded in follow-ups. All messages and documents are invented."""

import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent
from xml.sax.saxutils import escape

import pytest
from django.conf import settings
from django.db import connection


def child(code, *args, **env):
    return subprocess.run(
        [sys.executable, "-B", "-c", dedent(code), *args],
        cwd=settings.BASE_DIR,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **env},
        text=True,
        capture_output=True,
        check=True,
        timeout=40,
    )


# Leave the installed WeasyPrint package in place. Only its lookup of the native Pango
# library fails, as on a host missing that dependency. No files or libraries are replaced.
NO_PANGO = """
import os, sys
from cffi import FFI
native_load = FFI.dlopen
missing_loads = []
def load(self, name, *args, **kwargs):
    if isinstance(name, str) and "pango" in name.lower():
        missing_loads.append(name)
        raise OSError("Synthetic host without the Pango shared library")
    return native_load(self, name, *args, **kwargs)
FFI.dlopen = load
"""

WSGI_HEALTH = """
import json
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults
from django.db.backends.base.base import BaseDatabaseWrapper
from PIL import ImageFile
db_guard = patch.object(BaseDatabaseWrapper, "connect", side_effect=AssertionError("unexpected DB"))
db_guard.start()
initial_mode = ImageFile.LOAD_TRUNCATED_IMAGES
from config.wsgi import application
from core import pdf
def health():
    env = {}
    setup_testing_defaults(env)
    env.update(PATH_INFO="/health/", HTTP_HOST="testserver", REMOTE_ADDR="127.0.0.1")
    status = []
    response = application(env, lambda code, headers: status.append(code))
    try:
        body = json.loads(b"".join(response))
    finally:
        response.close()
    return [status[0], body["status"]]
"""


def test_wsgi_serves_health_and_two_pdfs_after_startup_with_the_original_image_mode(renderer):
    code = (
        WSGI_HEALTH
        + """
from concurrent.futures import ThreadPoolExecutor
assert "weasyprint" in __import__("sys").modules
assert pdf.renderer_error() is None
with ThreadPoolExecutor(max_workers=2) as pool:
    files = list(pool.map(pdf.render_document, ["<p>Example A</p>", "<p>Example B</p>"]))
print(json.dumps([health(), [f.startswith(b"%PDF-") for f in files],
                  initial_mode, ImageFile.LOAD_TRUNCATED_IMAGES]))
"""
    )
    assert json.loads(child(code).stdout.splitlines()[-1]) == [
        ["200 OK", "ok"],
        [True, True],
        False,
        False,
    ]


def test_wsgi_serves_health_without_pango_and_refuses_renders_without_retrying_the_import():
    code = (
        NO_PANGO
        + WSGI_HEALTH
        + """
attempts_on_start = len(missing_loads)
assert attempts_on_start > 0
assert isinstance(pdf.renderer_error(), OSError)
refusals = []
for text in ("Example A", "Example B"):
    try:
        pdf.render_document("<p>" + text + "</p>")
    except pdf.RenderError as exc:
        refusals.append("not available on this server" in str(exc))
print(json.dumps([health(), refusals, len(missing_loads) == attempts_on_start,
                  initial_mode, ImageFile.LOAD_TRUNCATED_IMAGES]))
"""
    )
    assert json.loads(child(code).stdout.splitlines()[-1]) == [
        ["200 OK", "ok"],
        [True, True],
        True,
        False,
        False,
    ]


@pytest.mark.django_db
def test_dumpdata_without_pango_emits_the_same_json_to_stdout_and_a_file(tmp_path):
    from django.contrib.contenttypes.models import ContentType

    database = connection.settings_dict["NAME"]
    assert database.startswith("test_")
    assert not ContentType.objects.filter(pk=-1).exists()
    code = (
        NO_PANGO
        + """
import runpy
from django.conf import settings
from django.db import connection
target = os.environ["REVIEW_EXPORT_DATABASE"]
assert target.startswith("test_")
settings.DATABASES["default"]["NAME"] = target
assert connection.settings_dict["NAME"] == target
sys.argv = ["manage.py", "dumpdata", "contenttypes.contenttype", "--pks=-1", *sys.argv[1:]]
try:
    runpy.run_path("manage.py", run_name="__main__")
finally:
    assert missing_loads
    from core import pdf
    try:
        pdf.render_document("<p>Example</p>")
    except pdf.RenderError as exc:
        refused = "not available on this server" in str(exc)
    else:
        refused = False
    if not refused:
        raise SystemExit("A render without Pango was not refused with the documented message.")
"""
    )
    output = tmp_path / "contenttypes.json"
    child(code, "--output", str(output), REVIEW_EXPORT_DATABASE=database)
    expected = json.loads(output.read_text())
    assert expected == []
    stdout = child(code, REVIEW_EXPORT_DATABASE=database).stdout
    assert stdout.strip() == output.read_text().strip(), (
        "A missing optional PDF library added text before the JSON emitted by dumpdata"
    )
    assert json.loads(stdout) == expected


@pytest.fixture
def no_system_fonts(tmp_path):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    config = tmp_path / "fonts.conf"
    config.write_text(
        f"<fontconfig><dir>{escape(str(fonts))}</dir>"
        f"<cachedir>{escape(str(tmp_path / 'cache'))}</cachedir></fontconfig>"
    )
    return {"FONTCONFIG_FILE": str(config), "XDG_CACHE_HOME": str(tmp_path)}


@pytest.mark.parametrize("entry", ["wsgi", "manage"])
def test_default_startup_preserves_the_entry_points_stdout_without_system_fonts(
    renderer, no_system_fonts, entry
):
    code = """
        import runpy, sys
        if sys.argv[1] == "wsgi":
            from config.wsgi import application
            assert callable(application)
        else:
            sys.argv = ["manage.py", "findstatic", "css/app.css", "--first", "--verbosity", "0"]
            runpy.run_path("manage.py", run_name="__main__")
        from core.pdf import renderer_error
        assert renderer_error() is None
    """
    completed = child(code, entry, **no_system_fonts)
    if entry == "manage":
        assert Path(completed.stdout.strip()) == settings.BASE_DIR / "static/css/app.css"
    else:
        assert completed.stdout == ""


@pytest.mark.parametrize("entry", ["wsgi", "manage"])
def test_logo_and_two_concurrent_renders_after_each_entry_point(renderer, entry):
    from reports.tests.test_review_round3_printing import COLD_IMPORT

    if entry == "wsgi":
        completed = child(
            "from config.wsgi import application\nassert callable(application)\n" + COLD_IMPORT
        )
    else:
        completed = child(
            """
            import runpy, sys
            command = sys.argv[1]
            sys.argv = ["manage.py", "shell", "--no-startup", "--verbosity", "0", "-c", command]
            runpy.run_path("manage.py", run_name="__main__")
            """,
            COLD_IMPORT,
        )
    observation = json.loads(completed.stdout.splitlines()[-1])
    assert observation["reports"] == [True, True]
    assert observation["before"] is observation["after"] is False
    assert observation["dimensions"] == [48, 64]
    assert observation["during_decode"] == [False]
