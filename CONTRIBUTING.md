# Contributing

```bash
git clone https://github.com/Arshad-13/CryptoIntel-MCP
cd CryptoIntel-MCP
uv sync --all-extras
```

Before opening a pull request:

```bash
uv run ruff check --fix src tests scripts
uv run ruff format src tests scripts
uv run mypy
uv run pytest                                   # offline, a few seconds
uv run pytest -m live                           # calls the real public APIs
uv run python scripts/generate_api_docs.py      # if you changed a tool
```

- Fix a bug by first adding a test that fails because of it.
- Test providers against recorded real responses, not invented ones.
- Any claim about accuracy or performance needs a script in `scripts/` that reproduces it.

How the code is organised: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

To release, set the version in `pyproject.toml`, run `uv lock` and `uv run python scripts/build_bundle.py --sync`, update `docs/CHANGELOG.md`, and push a tag such as
`v2.0.0`. The first release also needs a trusted publisher on PyPI for `release.yml` with the environment `pypi`.
