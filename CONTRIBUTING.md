# Contributing to OpenBGA Pathology LIMS

Bug reports, documentation and pull requests are welcome. Use synthetic data in examples,
screenshots, tests and reports: invented laboratories, client organizations, clinicians, patients
and diagnoses, never a real record and never a real pathology report, even a published sample.
Everything committed is public. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md) and
report vulnerabilities through the [security policy](SECURITY.md).

## Before you start

Search existing issues and pull requests. Discuss new workflows, schema changes and dependencies
in an issue before starting implementation. Branch from `develop` and open your pull request
against `develop`. The [product scope](docs/product.md) and [architecture](docs/architecture.md)
describe the intended scope and the design constraints; the [roadmap](docs/roadmap.md) lists the
planned work.

## Making a change

- Check permissions, capabilities and client ownership on the server for every read and write.
  Commit each change, its concurrency checks and its attributed audit event in one transaction.
- Keep audit history append-only. Add a record and a reason for corrections. Store quantities
  exactly with Python `Decimal` and PostgreSQL `numeric`.
- Add a migration for each schema change. Keep already published migrations intact and document
  upgrade steps. Include regression coverage for changed behaviour.
- Keep deployment policy under the laboratory's control. For a regulatory requirement, cite
  the primary source, jurisdiction and date. Do not write that the software makes a laboratory
  accredited, certified, compliant or validated, or that it is a medical device.
- Treat patient information as in [safeguards](docs/safeguards.md): mark the field that holds it
  (`core/patient_information.py`), require the explicit capability to read it, leave an access
  record, and keep it out of email, logs and audit payloads. A notice names a case number only.
- Do not add licensed content: procedure codes, clinical terminologies, staging manuals, cancer
  reporting protocols or report templates that need a licence. Laboratories enter or load them
  under their own licence.
- Do not hard-code one country's identifier, payer, code set, date or name format.
- Follow the [UI standards](docs/ui-standards.md). Check user-facing changes on a phone and a
  desktop in both light and dark themes. Update the operator help in `docs/pages/` for changes
  to a page, field, action, permission or workflow.
- For a change visible to users, deployers or integrators, add a release note and regenerate
  `CHANGELOG.md`. Explain internal-only changes in the pull request.

### Release notes

Add a file named `changelog.d/YYYY-MM-DD-short-description.md`. Its front matter has four
required fields as in the example below. Write the summary in the terms people see in the
application. For a migration, setting or upgrade, add a `## Technical notes` section.

```markdown
---
date: 2026-11-18
type: added
impact: medium
title: Filter clients by site
---
Staff can narrow the client list to organizations with an active site.
```

Use `added`, `changed`, `fixed`, `removed`, `deprecated` or `security` for the type.
Use `high` for new workflows, security fixes or required operator action, `medium` for a
noticeable improvement and `low` for small fixes. Run `uv run python manage.py changelog` and
include the generated file with your entry.

## Verify your change

For workflow-only changes, run `actionlint` and the affected workflow tests locally.
For application changes, follow [Local development](README.md#local-development).
With `DEBUG=true` and your local `DATABASE_URL` exported, select the relevant checks below.

```sh
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run python manage.py changelog --check
uv run python manage.py collectstatic --noinput
uv run pytest tests/test_dockerignore.py  # Example for a Docker context change.
```

Run the affected tests and browser journeys locally. Include a regression test for each
behaviour change. Broaden coverage for shared contracts, permissions and migrations.
Record the tested commit, commands and results on the PR. Use `uv run pytest` when a
change needs the complete application suite.

PostgreSQL must allow the configured user to create a separate test database. To run concurrent
test sessions, set `TEST_DATABASE_NAME` to a unique disposable database name beginning with
`test_`. Collect static assets again after changing templates' assets.

Tests that render a PDF skip where WeasyPrint's system libraries are missing
([Local development](README.md#local-development)), and tests that read a finished PDF skip where
Poppler's programs (`pdftotext`, `pdffonts`, `pdftoppm`) are missing: `brew install poppler` on
macOS, `apt-get install poppler-utils` on Debian. The full CI suite installs both and sets
`REQUIRE_WEASYPRINT=1`, so that either missing fails instead. Set it too when you change PDF
output. With Homebrew on macOS, run
`DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib REQUIRE_WEASYPRINT=1 .venv/bin/python -m pytest`.

### Browser journeys

The headless browser suite starts its own server on an ephemeral port and uses a separate
PostgreSQL test database. With `TEST_DATABASE_NAME` set, the browser database adds the
suffix `_e2e`.

```sh
uv sync --frozen --group e2e
uv run --group e2e playwright install chromium
uv run --group e2e python manage.py collectstatic --noinput
uv run --group e2e pytest -c e2e/pytest.ini e2e
```

When iterating, replace the final `e2e` argument with the affected journey files.
For a new or changed page, run `e2e/test_accessibility.py`. It opens every page the demonstration
leads to. If the page needs a state the demonstration does not hold, add its route to that file's
`OTHER_STATES` and run the page's own journey with `--accessibility=build/pages.txt`, which also
[checks the pages](docs/accessibility.md) the journey uses and lists them in that file.
On Linux, add `--with-deps` to the browser installation command.

### GitHub checks

On `develop`, GitHub runs the security checks and, on each push, a `deploy check`: the
[workflow](.github/workflows/checks.yml)'s container smoke builds the image, migrates an empty
database, checks for missing migrations, seeds and resets the synthetic demonstration as its reset
job does, and starts the server. It runs no tests. Review the diff, local results and
[security checks](SECURITY.md#what-is-checked) for the current revision before merging.
The [public demonstration](docs/operations.md#public-demonstration) deploys each push to
`develop` once those checks pass, so testers see a merge without waiting for a release. A failed
or cancelled deploy check leaves the demonstration on its last good commit.

Open a release PR from `develop` to `main`. Once the PR is ready, GitHub checks the
merge result, including the PostgreSQL suite, browser journeys and a container smoke
test. Confirm `full-result` succeeded for the current candidate before release. If a
separate release check is needed, run [the workflow](.github/workflows/checks.yml)
manually and enter the full reviewed commit SHA. It fails if the ref has moved.

### Security checks

The [security policy](SECURITY.md#what-is-checked) lists when each scan runs.
To check dependencies, secrets and the container image locally, install
[gitleaks](https://github.com/gitleaks/gitleaks), [Grype](https://github.com/anchore/grype) and
[Syft](https://github.com/anchore/syft). The commands write their output under `build/`, which Git
ignores. The dependency audit lists a copy of the files Git would commit, so that local state such
as `.venv/` or `.local/` is not scanned:

```sh
rm -rf build/scan && mkdir -p build/scan
git ls-files --cached --others --exclude-standard -z | tar --null -T - -cf - | tar -xf - -C build/scan
syft scan "dir:$PWD/build/scan" --config .syft.yaml --output cyclonedx-json@1.6=build/dependencies.cdx.json
python3 tools/security/sbom_coverage.py build/dependencies.cdx.json --locked
python3 tools/security/grype_gate.py dependencies --grype "$(command -v grype)" build/dependencies.cdx.json
```

The secret scan reads the history as text, merge commits included, file by file. It uses
gitleaks' default rules without the default list of files gitleaks never scans by name, built from
the default configuration of the pinned release, checked against the checksum pinned in
`secrets.yml`:

```sh
mkdir -p build
curl -fsSL -o build/gitleaks-default.toml \
  https://raw.githubusercontent.com/gitleaks/gitleaks/v8.30.1/config/gitleaks.toml
echo "e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf  build/gitleaks-default.toml" \
  | shasum -a 256 -c
python3 tools/security/gitleaks_config.py build/gitleaks-default.toml .gitleaks.toml \
  > build/gitleaks.toml
gitleaks git --log-opts="--text --diff-merges=first-parent HEAD" --ignore-gitleaks-allow \
  --redact --config build/gitleaks.toml .
```

The image scan builds the image, lists it and checks the listing against what the image reports:

```sh
docker build --tag pathology-lims:local .
syft scan docker:pathology-lims:local --config .syft.yaml --output cyclonedx-json@1.6=build/pathology-lims.cdx.json
docker run --rm --user 0 --entrypoint python --volume "$PWD/tools/security:/probe:ro" \
  pathology-lims:local /probe/image_contents.py > build/image-contents.json
python3 tools/security/sbom_coverage.py build/pathology-lims.cdx.json --image build/image-contents.json
python3 tools/security/grype_gate.py image --grype "$(command -v grype)" build/pathology-lims.cdx.json
```

When a check fails:

- **A real secret**: revoke or rotate it first. Removing it from the branch does not remove it
  from history, and anything pushed to a public branch must be treated as exposed.
- **A synthetic test value**: add the exact value to `.gitleaks.toml` with a comment saying where
  it is used.
- **A vulnerable dependency**: update it (`uv lock --upgrade-package NAME`, a newer base image, or
  a new vendored copy as `static/vendor/README.md` describes). If the vulnerability does not apply
  or no fixed release exists yet, add an entry to `.grype.yaml` with the package version and the
  reason, and say so in the pull request.
- **A static analysis alert**: fix the code. A false positive is dismissed in the alert with the
  reason, by a maintainer.
- **"cannot be trusted"** or **"does not list"**: the check could not prove that it would find a
  problem, so its clean result is not used. Read the message: a scanner or database that did not
  load, a setting that hides the known finding, or a package the listing misses.

### Presentation website

The [project site](https://openbga.github.io/pathology-lims/) is built from `website/` and
published from `main` by the `pages` workflow. Its roadmap page and the overview's list of what is
built next are rendered from `docs/roadmap.md` each time, so change planned work there. The build
needs only Python and stops at a broken link or at roadmap Markdown the page cannot show. To
preview a change:

```sh
python3 tools/website/build.py
python3 -m http.server --bind 127.0.0.1 --directory build/website
```

When a roadmap item ships, update the Built and Planned marks on `website/index.html` in the same
change. After changing a page that appears in the site's screenshots, recapture them with
`tools/website/shots.py` (its docstring gives the command), then check their alt text and captions
in `website/index.html`. No screenshot shows patient information, invented or not.

## Pull requests

Describe the change, why it matters and how you tested it. Call out changes to permissions,
stored history or migrations. Include before and after screenshots for interface changes.

## Licence of contributions

By submitting a contribution, you confirm you have the right to submit it under
[AGPL-3.0-only](LICENSE). Preserve [third-party notices](THIRD_PARTY_NOTICES.md).
