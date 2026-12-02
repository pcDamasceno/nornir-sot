# Contributing to nornir-sot

Thanks for helping! Bug reports, new platforms, plugins and doc fixes are all
welcome.

## Before you start

- **New vendor or new source of truth?** Consider shipping it as a plugin in
  its own package first. See [docs/plugins.md](docs/plugins.md). Built-ins
  register through the same entry points, so a good plugin can be upstreamed
  later with no changes.
- **Bigger changes** (contract/schema changes, new CLI behaviour): open an
  issue to discuss before writing the code.

## Development setup

```bash
uv sync --extra dev --extra infrahub
uv run ruff check .
uv run pytest
npm --prefix frontend ci && npm --prefix frontend test   # the web UI
```

The Infrahub live integration test (`tests/integration/`) skips itself unless
`INFRAHUB_LIVE_TEST=1` is set. See "Live integration test" in
[docs/infrahub.md](docs/infrahub.md) for how to run it.

## Pull requests

- Add or update tests for behaviour changes. Parser changes should come with a
  captured device output fixture.
- Keep `ruff check .` clean, the suite green on Python 3.10+, and the frontend
  tests passing.
- Update the relevant doc in `docs/` or `nornir_sot/README.md`.
- **Never commit real credentials, tokens, hostnames or IPs.** Use
  `nornir_sot/.env` (git-ignored) for secrets. Use the `local/` directory or
  `*.local.yaml` files (both git-ignored) for your own inventory and settings,
  and use documentation addresses such as `192.0.2.0/24` or `example.com` in
  examples.

## Reporting bugs

Include the platform, the collector, the nornir-sot version, and the relevant
part of the run log. Redact hostnames, IPs and credentials before posting.

## Releasing (maintainers)

Bump `version` in `pyproject.toml`, commit, then tag it:
`git tag v0.2.0 && git push origin v0.2.0`. After CI passes,
[release.yml](.github/workflows/release.yml) publishes to PyPI and pushes
`ghcr.io/pcdamasceno/nornir-sot:<version>` and `:latest`.
