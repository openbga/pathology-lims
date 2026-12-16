"""CI should do one focused run or explicitly request the full candidate checks."""

import subprocess
from pathlib import Path

import pytest
import yaml

from tools.ci import pr_checks

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path",
    [
        "accounts/roles.py",
        "core/audit.py",
        "clients/permissions.py",
        "clients/migrations/0002_edit.py",
        "templates/includes/panel.html",
        "uv.lock",
        ".github/workflows/checks.yml",
        "tests/test_removed.py",
        "new application/unknown",
    ],
)
def test_full_even_when_mixed_with_documentation(path):
    assert pr_checks.select(["README.md", path]) is None


def test_narrow_changes_pick_their_own_tests():
    assert pr_checks.select(["docs/operations.md"]) == set()
    assert pr_checks.select(["docs/roadmap.md"]) == {"tests/test_website.py"}
    assert pr_checks.select(["docs/pages/example.json"]) == {"tests/test_page_docs.py"}
    assert "tests/test_ui_standards.py" in pr_checks.select(["templates/clients/list.html"])
    assert pr_checks.select(["clients/views.py"]) == {"clients/tests/test_views.py"}
    assert pr_checks.select(["tests/test_auth.py"]) == {"tests/test_auth.py"}


def test_bulk_changes_are_deferred_to_the_full_suite():
    assert pr_checks.select([f"docs/{i}.md" for i in range(101)]) is None
    changed_tests = [
        "tests/test_" + name + ".py"
        for name in (
            "auth",
            "css_tokens",
            "ui_standards",
            "icons",
            "page_docs",
            "controls",
            "dockerignore",
        )
    ]
    assert pr_checks.select(changed_tests) is None


@pytest.mark.parametrize(
    ("base", "draft", "paths", "full"),
    [
        ("", "", b"", "true"),  # Schedule and manual releases.
        ("base", "true", b"core/audit.py\0", "false"),
        ("base", "false", b"docs/guide\nnotes.md\0", "false"),
        ("base", "false", b"core/audit.py\0docs/audit.md\0", "true"),
    ],
)
def test_dispatch_and_draft_policy(base, draft, paths, full, tmp_path, monkeypatch):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("PR_BASE", base)
    monkeypatch.setenv("DRAFT", draft)
    commands = []
    monkeypatch.setattr(pr_checks.subprocess, "check_output", lambda command: paths)
    monkeypatch.setattr(
        pr_checks.subprocess, "run", lambda command, check: commands.append((command, check))
    )
    pr_checks.main()
    assert output.read_text() == f"full={full}\n"
    if base:
        command, check = commands.pop()
        assert check and pr_checks.SMOKE.issubset(command)
    assert not commands


def test_full_checks_are_conditional_and_aggregated():
    workflow = yaml.load(
        (ROOT / ".github/workflows/checks.yml").read_text(), Loader=yaml.BaseLoader
    )
    events = workflow["on"]
    assert set(events["pull_request"]["types"]) >= {
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
        "converted_to_draft",
    }
    assert "schedule" in events and "workflow_dispatch" in events
    assert "pull_request" in workflow["concurrency"]["cancel-in-progress"]
    jobs = workflow["jobs"]
    assert jobs["quick"]["outputs"]["full"] == "${{ steps.scope.outputs.full }}"
    scope = next(step for step in jobs["quick"]["steps"] if step.get("id") == "scope")
    assert "pr_checks.py" in scope["run"]
    assert "pull_request.draft" in scope["env"]["DRAFT"]
    gate = jobs["full-result"]
    assert set(gate["needs"]) == {"quick", "application", "browser", "container-smoke"}
    assert "always()" in gate["if"]
    assert gate["steps"][0]["run"] == 'test "$SUCCESS" = true'
    assert "needs.quick.result == 'success'" in gate["steps"][0]["env"]["SUCCESS"]
    for job in ("application", "browser", "container-smoke"):
        assert jobs[job]["needs"] == "quick"
        assert "needs.quick.outputs.full == 'true'" in jobs[job]["if"]
        assert f"needs.{job}.result == 'success'" in gate["steps"][0]["env"]["SUCCESS"]
    assert events["push"] == {"branches": ["main"]}
    assert "github.event_name != 'push'" in jobs["quick"]["if"]
    assert "github.event_name == 'push'" in jobs["container-smoke"]["if"]
    for suite in ("application", "browser"):
        assert int(jobs[suite]["strategy"]["max-parallel"]) <= 3


def test_manual_run_refuses_a_stale_candidate():
    workflow = yaml.load(
        (ROOT / ".github/workflows/checks.yml").read_text(), Loader=yaml.BaseLoader
    )
    assert workflow["on"]["workflow_dispatch"]["inputs"]["candidate"]["required"] == "true"
    verify = workflow["jobs"]["quick"]["steps"][0]
    assert verify["if"] == "github.event_name == 'workflow_dispatch'"
    assert verify["env"]["CANDIDATE"] == "${{ inputs.candidate }}"
    for sha, expected in (("a" * 40, 0), ("b" * 40, 1)):
        step = subprocess.run(
            ["sh", "-c", verify["run"]], env={"CANDIDATE": "a" * 40, "GITHUB_SHA": sha}
        )
        assert step.returncode == expected
