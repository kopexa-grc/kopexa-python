# Contributing

You need [uv](https://docs.astral.sh/uv/).

```bash
make check   # format, lint, types, tests with coverage
make generate   # after a change to openapi/ or scripts/generate.py
```

- Never edit `src/kopexa/_generated/`; the generator writes it.
- A bug fix starts with a failing test in `tests/test_regressions.py`.
- `tests/contract.json` is what users rely on. If you mean to change it, run
  `uv run python tests/test_contract.py` and say so in the pull request.
- Tests need no network. Those in `tests/live/` run by hand against a test space.
- Commits and pull request titles follow
  [Conventional Commits](https://www.conventionalcommits.org).

## Releases

Release Please keeps a pull request open with the next version and the changelog.
Merging it sets the tag `v1.2.3` and publishes to PyPI. The version stands in no
file; the package takes it from the tag.

Please report security problems as described in [SECURITY.md](SECURITY.md), not as
an issue.
