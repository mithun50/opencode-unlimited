# Contributing to opencode-unlimited

Thanks for helping. This guide covers setup, tests, and how to send a change.

By taking part you agree to follow the [Code of Conduct](https://github.com/mithun50/opencode-unlimited/blob/main/CODE_OF_CONDUCT.md). Report security problems privately as described in [SECURITY.md](https://github.com/mithun50/opencode-unlimited/blob/main/SECURITY.md), not in issues.

## Ways to contribute

- Report a bug or request a feature: [open an issue](https://github.com/mithun50/opencode-unlimited/issues/new/choose)
- Improve the [docs](https://github.com/mithun50/opencode-unlimited/tree/main/docs)
- Fix an issue labelled [`good first issue`](https://github.com/mithun50/opencode-unlimited/labels/good%20first%20issue)

## Development setup

```bash
git clone https://github.com/mithun50/opencode-unlimited.git
cd opencode-unlimited
python -m venv .venv
source .venv/bin/activate          # Windows: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev,dashboard]"
```

Python 3.10 or newer is required. Tor and WARP are not needed for the test suite.

## Running checks

```bash
pytest                 # full suite, about a minute
pytest -k network      # only the network-flow tests
ruff check src tests   # lint
```

All tests run on localhost. They start their own fake upstream servers, SOCKS5 lanes, and TLS certificates (via [`trustme`](https://pypi.org/project/trustme/)), so they need no internet access. See [docs/testing.md](https://github.com/mithun50/opencode-unlimited/blob/main/docs/testing.md) for what each test file covers and for the manual end-to-end checks.

## Making a change

1. Fork the repo and create a branch from `main`, for example `fix/connect-timeout`.
2. Make the change. Keep it focused, one fix or feature per pull request.
3. Add tests. A bug fix needs a regression test that fails without the fix.
4. Run `pytest` and `ruff check` locally.
5. Update the docs and the `Unreleased` section of [CHANGELOG.md](https://github.com/mithun50/opencode-unlimited/blob/main/CHANGELOG.md) if behaviour changes.
6. Open a pull request. Describe the root cause for bug fixes, not just the change.

## Code style

- Follow the existing structure. Line length is 100 (`ruff` config in `pyproject.toml`).
- Type-annotate new functions.
- Log through `logging.getLogger(__name__)`. Don't call `logging.basicConfig` in library modules.
- Use plain ASCII in code, comments, and docs.
- Don't add runtime dependencies that need a Rust or C toolchain. The package must keep installing on Termux.

## Commit messages

Use short imperative subjects, for example `Fix CONNECT failover when a SOCKS lane is down`. Reference issues with `Fixes #123` in the body.

## Releases

Maintainers bump `__version__` in `src/opencode_unlimited/__init__.py` and `version` in `pyproject.toml`, move the `Unreleased` changelog entries under the new version, and tag `vX.Y.Z`.
