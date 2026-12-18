# Contributing

Thank you for contributing to the Vorwerk integration. Keep changes focused,
protect user data, and preserve compatibility with supported robots and Home
Assistant versions.

## Development environment

Use a supported Python version from the test matrix in
`.github/workflows/tests.yml`. Create a virtual environment and install one of
the test requirement sets:

```shell
python -m venv .venv
```

Activate it in Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Or activate it on Linux and macOS:

```shell
source .venv/bin/activate
```

Then install the requirement set for the test environment you want to use:

```shell
python -m pip install -r requirements_test.txt
python -m pip install ruff
```

Use `requirements_test_min.txt` to reproduce the minimum supported Home
Assistant environment. The test matrix in `.github/workflows/tests.yml` is the
authoritative source for supported test combinations.

Do not add credentials, one-time codes, access tokens, robot secrets, serial
numbers, device IDs, personal names, sensitive URLs, headers, or unfiltered
response bodies to source files, fixtures, logs, or issue reports.

## Branches and pull requests

Create a focused feature or fix branch from the current `main` branch. Keep
unrelated changes separate and update the branch from `main` before final
review when necessary.

Open a draft pull request while work, testing, or hardware validation is still
in progress. Mark it ready only when its scope and behavior are stable, the
documentation and changelog are current, and all required checks pass. Do not
use a pull request branch to publish a regular release.

## Code quality and tests

Follow the existing code style and keep changes minimal. New behavior and bug
fixes require regression tests. Run the complete test suite against both
requirement sets before requesting final review:

```shell
python -m pytest --cov=custom_components.vorwerk --cov-report=term-missing --cov-fail-under=95
```

Also run Ruff, compile the Python sources, and check the patch for whitespace
errors:

```shell
python -m ruff check custom_components tests
python -m compileall custom_components tests
git diff --check
```

Pull requests run both pytest environments, HACS validation, and Hassfest via
the workflows in `.github/workflows/`.

## Changelog

Maintain `CHANGELOG.md` under `[Unreleased]` for user-visible changes. Use the
existing Keep a Changelog categories:

- `Added` for new features
- `Changed` for behavior, documentation, or maintenance changes
- `Fixed` for bug fixes

Keep entries concise and describe the user-visible result. Move the relevant
entries into a dated version section when preparing a release.

## Versioning

The project uses calendar versions in `YYYY.M.N` format. `N` is the release
counter within the month, independent of the type of changes. Months do not
have a leading zero; for example, `2026.9.1` is valid and `2026.09.1` is not.

Development builds use `YYYY.M.N-dev.D+sanitized.branch.name`:

- Use the actual Git branch name as metadata.
- Replace characters that are not valid in the version with dots.
- Increment `D` for every newly provided test build.
- Maintain the development counter independently for each branch.

For example, the first test build from `feature/vr7-support` is
`2026.12.2-dev.1+feature.vr7-support`, and the first test build from `fix/auth`
is `2026.12.2-dev.1+fix.auth`. Branch metadata identifies the source branch.
The development counter distinguishes test builds from the same branch.
Branch metadata does not define an update order between branches.

The `version` field in `custom_components/vorwerk/manifest.json` is the single
source of the version. Do not add runtime Git lookups, separate version files,
or another version dependency.

Regular releases are created from `main` and use only `YYYY.M.N`. They must not
contain a development number or branch metadata. Development builds are not
regular releases and must not be published by the release workflow.

## Release preparation and publication

Before creating a release:

1. Select the next `YYYY.M.N` release counter for the current month.
2. Set the exact version in `custom_components/vorwerk/manifest.json`.
3. Move the release notes from `[Unreleased]` into a matching dated section in
   `CHANGELOG.md`.
4. Run both complete test environments, Ruff, compileall, HACS, Hassfest, and
   `git diff --check`.
5. Merge the reviewed changes into `main`.
6. Create and push the exactly matching `vYYYY.M.N` tag.

The manifest version, changelog version, and tag must match exactly. Pushing a
matching release tag starts `.github/workflows/release.yml`, which verifies the
tag and manifest, runs both test environments, HACS, and Hassfest, and creates
the GitHub release only after all jobs succeed.
