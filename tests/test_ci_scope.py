"""Keep application verification on release candidates, and on development only security checks
and the demonstration's deploy check."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def load_workflow(filename):
    return yaml.load((WORKFLOWS / filename).read_text(), Loader=yaml.BaseLoader)


def test_changelog_runs_only_on_release_pull_requests():
    events = load_workflow("changelog.yml")["on"]
    assert set(events) == {"pull_request"}
    assert events["pull_request"]["branches"] == ["main"]


def test_only_release_candidates_run_application_checks():
    workflow = load_workflow("checks.yml")
    events = workflow["on"]
    assert set(events) == {"pull_request", "push", "workflow_dispatch"}
    assert events["pull_request"]["branches"] == ["main"]
    assert events["push"] == {"branches": ["develop"]}
    assert set(events["pull_request"]["types"]) >= {
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
        "converted_to_draft",
        "edited",
    }
    assert "pull_request" in workflow["concurrency"]["cancel-in-progress"]
    jobs = workflow["jobs"]
    assert "!github.event.pull_request.draft" in jobs["candidate"]["if"]
    assert "github.event_name == 'pull_request' &&" in jobs["candidate"]["if"]
    assert "github.event.changes.base" in jobs["candidate"]["if"]
    gate = jobs["full-result"]
    assert set(gate["needs"]) == {"candidate", "application", "browser", "container-smoke"}
    assert gate["if"] == "always() && needs.candidate.result != 'skipped'"
    assert "deferred checks" in gate["name"]
    assert gate["steps"][0]["run"] == 'test "$SUCCESS" = true'
    for job in gate["needs"]:
        assert f"needs.{job}.result == 'success'" in gate["steps"][0]["env"]["SUCCESS"]
    for job in ("application", "browser", "container-smoke"):
        assert jobs[job]["needs"] == "candidate"
    for job in ("application", "browser"):
        assert "if" not in jobs[job]
    for suite in ("application", "browser"):
        assert int(jobs[suite]["strategy"]["max-parallel"]) <= 3


def test_a_push_to_develop_runs_only_the_deploy_check():
    """The demonstration deploys develop once the commit's checks pass: on that push the container
    smoke runs alone, named `deploy check`, and adds the reset the Render reset job runs."""
    workflow = load_workflow("checks.yml")
    jobs = workflow["jobs"]
    # The candidate is skipped on a push, so the suites that need it are skipped too.
    assert "github.event_name == 'push'" not in jobs["candidate"]["if"]
    smoke = jobs["container-smoke"]
    assert smoke["name"] == (
        "${{ github.event_name == 'push' && 'deploy check' || 'container-smoke' }}"
    )
    assert " ".join(smoke["if"].split()) == (
        "!cancelled() && (needs.candidate.result == 'success' || "
        "(github.event_name == 'push' && needs.candidate.result == 'skipped'))"
    )
    steps = {step.get("name", ""): step for step in smoke["steps"]}
    runs = "\n".join(
        step.get("run", "")
        for step in smoke["steps"]
        if step.get("if") != "github.event_name != 'push'"
    )
    for command in (
        "docker build",
        "manage.py migrate --noinput",
        "manage.py makemigrations --check --dry-run",
        "manage.py reset_demo --noinput --announce-accounts",
        "/health/",
        "/ready/",
    ):
        assert command in runs, command
    reset = steps["Reset the seeded demonstration as the Render reset job does"]
    assert reset["if"] == "github.event_name == 'push'"
    assert "ALLOW_DEMO_RESET=true" in reset["run"] and "openssl rand" in reset["run"]
    assert "ALLOW_DEMO_RESET" not in "".join(
        step.get("run", "") for step in smoke["steps"] if step is not reset
    )


def test_manual_run_refuses_a_stale_candidate():
    workflow = load_workflow("checks.yml")
    assert workflow["on"]["workflow_dispatch"]["inputs"]["candidate"]["required"] == "true"
    verify = workflow["jobs"]["candidate"]["steps"][0]
    assert verify["if"] == "github.event_name == 'workflow_dispatch'"
    assert verify["env"]["CANDIDATE"] == "${{ inputs.candidate }}"
    for sha, expected in (("a" * 40, 0), ("b" * 40, 1)):
        step = subprocess.run(
            ["sh", "-c", verify["run"]], env={"CANDIDATE": "a" * 40, "GITHUB_SHA": sha}
        )
        assert step.returncode == expected


def test_render_services_keep_the_release_branch_when_the_default_changes():
    for path in ("render.yaml", "render.demo.yaml"):
        services = yaml.safe_load((ROOT / path).read_text())["services"]
        assert services and all(service["branch"] == "main" for service in services)


def test_pages_publishes_only_main_including_manual_runs():
    workflow = load_workflow("pages.yml")
    assert workflow["on"]["push"]["branches"] == ["main"]
    assert workflow["jobs"]["deploy"]["if"] == "github.ref == 'refs/heads/main'"
