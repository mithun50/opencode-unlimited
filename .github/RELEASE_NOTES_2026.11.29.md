## opencode-unlimited v2026.11.29

A maintenance release. No functional changes; this is a code-quality pass on top of [v0.1.0](https://github.com/mithun50/opencode-unlimited/releases/tag/v0.1.0).

### Changed

- Fixed all 114 lint warnings reported by `ruff` across `src/` and `tests/`:
  - removed unused imports
  - modernized typing imports (`Optional[X]` / `List[X]` / `Dict[X]` to `X | None` / `list[X]` / `dict[X]`)
  - renamed an ambiguous single-letter variable (`l`) in `proxy_chain.py`
  - added `from exc` to six re-raised exceptions in `cli.py` so the original traceback is preserved instead of discarded
- No behavior, CLI flags, or config keys changed. Upgrading is a drop-in replacement for `0.1.0`.

### Install

```bash
pip install --upgrade opencode-unlimited
# or
pipx upgrade opencode-unlimited
```

### Verify

```bash
ocu version   # opencode-unlimited v2026.11.29
```

**Full diff:** https://github.com/mithun50/opencode-unlimited/commits/main
**Changelog:** https://github.com/mithun50/opencode-unlimited/blob/main/CHANGELOG.md#20261129
**PyPI:** https://pypi.org/project/opencode-unlimited/2026.11.29/

> Note: the `v0.1.0` git tag was removed from this repo after that release, though the `0.1.0` package version remains on PyPI permanently (PyPI never allows removing or reusing a published version number). `v2026.11.29` is the first tagged release in the current repo history.
