# F1-01 · Repo skeleton and CI

## Scope
- Package layout `src/veil/` with `domain/`, `ports/`, `adapters/`, `agent/`, `gate/`, `router/`, `eval/` (empty packages only in manual zones).
- `pyproject.toml` managed with uv, Python 3.12.
- ruff (lint + format), mypy --strict, pytest; pre-commit hooks.
- `Makefile` with `setup` and `check` working; `cluster-up`, `cluster-down` and `eval` as stubs that fail with a clear message.
- GitHub Actions workflow running `make check` on every PR.
- `.env.example` listing the expected variables, without values.

## Acceptance criteria
- [ ] `make setup && make check` passes on a clean clone.
- [ ] CI is green on the PR that adds it.
- [ ] No code inside manual zones beyond empty `__init__.py` files.
