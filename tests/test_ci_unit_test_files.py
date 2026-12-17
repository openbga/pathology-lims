"""CI splits the unit test files between jobs from tools/ci/unit_test_files.py: together the jobs
must run every test file that `pytest` collects, and each file once."""

import subprocess
import sys
import tomllib
from pathlib import Path

from tools.ci.unit_test_files import ROOT, unit_test_files


def test_the_listed_files_are_the_files_pytest_collects():
    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    files = {line.split("::", 1)[0] for line in collected.splitlines() if "::" in line}
    listed = unit_test_files()
    assert len(listed) == len(set(listed))
    assert set(listed) == files
    assert Path(__file__).resolve().relative_to(ROOT).as_posix() in listed


def test_every_application_test_directory_is_a_testpath():
    """An application's tests/ directory left out of testpaths is run neither by `pytest` nor by
    any CI job, and the test above cannot notice: it compares two lists that both miss it."""
    testpaths = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"][
        "ini_options"
    ]["testpaths"]
    directories = {
        "/".join(path.relative_to(ROOT).parts[:2])
        for path in ROOT.glob("*/tests/**/test_*.py")
        if not path.relative_to(ROOT).parts[0].startswith(".")
    }
    assert directories - set(testpaths) == set()
