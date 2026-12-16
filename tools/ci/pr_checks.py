"""Select focused tests on the pull request merge tree. Unknown changes get full CI when ready."""

import os
import re
import subprocess
import sys
from pathlib import Path

SMOKE = {"tests/test_dockerignore.py", "tests/test_ci_scope.py"}
UI = {"tests/test_ui_standards.py", "tests/test_css_tokens.py", "tests/test_icons.py"}


def select(paths):
    """Return extra tests for a narrow change, or None if it needs the full suite."""
    if len(paths) > 100:
        return None
    tests = set()
    for path in paths:
        if path.startswith("docs/pages/"):
            tests.add("tests/test_page_docs.py")
        elif path.startswith(("website/", "tools/website/")) or path == "docs/roadmap.md":
            tests.add("tests/test_website.py")
        elif path.startswith(("docs/", ".agents/", "changelog.d/")) or path in {
            "README.md",
            "AGENTS.md",
            "CONTRIBUTING.md",
            "CHANGELOG.md",
        }:
            continue
        elif re.fullmatch(r"(?:\w+/)?tests/test_\w+\.py", path) and Path(path).is_file():
            tests.add(path)
        elif path in ["catalog/views.py", "clients/views.py"]:
            tests.add(f"{path.split('/')[0]}/tests/test_views.py")
        elif path.startswith("templates/includes/"):
            return None
        elif path.startswith(("static/img/", "static/css/", "templates/")):
            tests.update(UI)
            tests.add("tests/test_page_docs.py")
        else:
            return None
    # Keep a large test-only draft from running an entire suite in the quick job.
    return tests if len(tests) <= 6 else None


def main():
    base = os.environ["PR_BASE"]
    # Manual and scheduled runs always verify the exact checked-out candidate.
    full = True
    if base:
        # Use both sides of moves and keep newlines in file names. A failed diff fails the job.
        diff = subprocess.check_output(
            ["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD"]
        )
        extra = select(os.fsdecode(diff).split("\0")[:-1])
        full = extra is None and os.environ["DRAFT"] != "true"
        subprocess.run(
            [sys.executable, "-m", "pytest", "-q", *sorted(SMOKE | (extra or set()))], check=True
        )
    print(f"Full verification selected: {full}")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"full={str(full).lower()}", file=output)


if __name__ == "__main__":
    main()
