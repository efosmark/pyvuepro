# Releasing pyvuepro

Before the first public release, review the full Git history and distribution contents for private identifiers, credentials and proprietary code/assets. Do not assume that deleting a file from the current tree removes its history.

## One-time setup

- Confirm the distribution name is available and configure a PyPI account with two-factor authentication.
- At https://pypi.org/manage/account/publishing/, register a pending Trusted Publisher with project `pyvuepro`, owner `efosmark`, repository `pyvuepro`, workflow `publish.yml`, environment `pypi`.
- Create the GitHub `pypi` environment and restrict deployments to release tags; require approval where supported.
- Review the pinned action versions and CI results. No PyPI API token is required.

## Release procedure

1. Ensure the working tree is clean and CI passes. Update the version in `pyproject.toml` and the documentation as appropriate.
2. Run `python -m build` in a clean checkout and `python -m twine check --strict dist/*`. Inspect the wheel and source archive contents. Install each in a fresh virtual environment outside the checkout.
3. Create a GitHub release with tag matching `v<project.version>`, e.g. `v0.1.0`. Publishing the release triggers the publishing workflow, which checks the version, runs tests and static analysis, builds and smoke-tests both distributions, then uploads the same artifacts using Trusted Publishing.
4. Verify `python -m pip install pyvuepro==0.1.0` in a fresh environment (substitute the release version). PyPI filenames cannot be reused; fix release defects in a new version.

The CI workflow runs checks and distribution smoke tests on Python 3.11–3.14 without publishing. Hardware behavior is not validated by CI.
