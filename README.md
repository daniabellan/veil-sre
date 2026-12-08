# veil-sre

Veil investigates infrastructure incidents in Kubernetes and explains them in plain language.
A local model pseudonymizes and compresses all telemetry before any call to a frontier model,
and fixes are proposed as pull requests, never applied directly.

See [docs/START_HERE.md](docs/START_HERE.md) for the map of the repo and
[docs/ROADMAP.md](docs/ROADMAP.md) for the phases.

## Development

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and the Infisical CLI
(one-time machine setup in [docs/SETUP.md](docs/SETUP.md)).

```bash
make setup   # install dependencies (uv.lock) and pre-commit hooks
make check   # ruff, mypy --strict, pytest: run before every PR
make help    # list all targets
```

`make cluster-up`, `make cluster-down` and `make eval` are placeholders until F1-02 and F1-08.
