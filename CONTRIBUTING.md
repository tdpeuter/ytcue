# Contributing to ytcue

Contributions are welcome.

## Getting started

1. Fork the repository on GitHub.
2. Clone your fork:
   ```bash
   git clone https://github.com/YOUR_USERNAME/ytcue.git
   cd ytcue
   ```
3. Install the development environment with [uv](https://docs.astral.sh/uv/):
   ```bash
   uv sync
   ```
4. Create a branch:
   ```bash
   git checkout -b feature/your-feature-name
   ```

## Checks

Run these before you open a pull request. `ruff` and `mypy` are configured in `pyproject.toml` (line length 100, `mypy` strict mode).

```bash
uv run ruff check .
uv run ruff format .
uv run mypy src
uv run pytest
```

`pytest` prints a coverage report. Add tests for new features.

## Documentation

If you change a command, flag, or default, update the matching page in `docs/` and the tool table in `README.md`. Each page has one job: `usage.md` for commands, `live.md` for `ytcue-live`, `heuristics.md` for parsing, `musicbee.md` for the CUE format.

## Pull requests

1. Commit with [Conventional Commits](https://www.conventionalcommits.org/) messages, such as `feat(cli): add --max-comments to ytcue-auto` or `docs(readme): update install steps`.
2. Push to your fork:
   ```bash
   git push origin feature/your-feature-name
   ```
3. Open a pull request against the main repository.

## Questions

Open an issue on GitHub.
