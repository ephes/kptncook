# AGENTS.md (kptncook)

Unofficial Python CLI (Typer) for KptnCook recipes: today's picks, dailies,
discovery, ingredient search, favorites backup, local JSON storage, Mealie sync,
and exports to Paprika, Tandoor, and Markdown. Pre-alpha and looking for
maintainers: favor stability over new features, preserve backward
compatibility, and document any API discoveries.

## Project structure
- `src/kptncook/`: package. `cli.py` defines the Typer app (exposed as
  `kptncook:cli`); `api.py` KptnCook client; `models.py` Pydantic models;
  `config.py` settings; `repositories.py` local JSON store; `mealie*.py`,
  `paprika.py`, `tandoor.py`, `markdown_exporter.py` sync/exporters;
  `services/` discovery/workflow logic; `release.py` release helper.
- `src/kptncook_setup/`: standalone `kptncook-setup` entry point.
- `tests/`: pytest suite (`conftest.py`, `tests/fixtures/`); mock HTTP for API
  clients.
- `tests/other_process.py`: one reusable second process for lock and
  special-file tests (fixture `other_process`). Wait for its messages or use
  `FakeClock` instead of pauses and elapsed-time limits, which fail under load.
- `notebooks/`: exploratory notebooks (excluded from ruff and test runs).
- `scripts/audit_python.py`: dependency audit (run by CI).
- `docs/architecture.md`: how the modules divide the work, and the refactoring plan.
- Local data: `~/.kptncook/kptncook.json` and `~/.kptncook/.env`
  (directory overridable via `KPTNCOOK_HOME`). See `README.md#environment`.

## Build, test, and development commands
- Install deps: `uv sync` (or `just install`).
- Lint/format: `just lint` (ruff format + ruff check).
- Type checks: `just typecheck` (mypy on `src`).
- Tests: `just test` (`uv run pytest`) or
  `just test-one tests/test_file.py::TestClass::test_case`.
- Lower bounds: `just test-lowest` (tests with the oldest allowed dependencies)
  after changing a dependency or using a newer feature of one.
- All gates: `just check` (lint, typecheck, test). These must pass before
  declaring work done.
- Git hooks: `uv run prek install -f` (prek runs `.pre-commit-config.yaml`);
  update revisions with `just update-hooks`.
- CI (`.github/workflows/ci.yml`) runs only on manual `workflow_dispatch`:
  dependency audit plus `just lint`, `just typecheck`, `just test`.
- `tests/mealie_integration_test.py` is skipped by default and must only ever
  target a disposable Mealie instance (`MEALIE_TEST_URL`, `MEALIE_TEST_TOKEN`,
  `MEALIE_TEST_DISPOSABLE=1`); see `README.md#disposable-mealie-integration-tests`.

## Coding style
- Python 3.10+ with type hints for public interfaces; Pydantic for data
  validation. New CLI commands go in `cli.py`.
- Ruff handles formatting and linting; prefer minimal, focused changes that
  follow existing patterns.

## Storage and export contracts
- Store JSON must have unique object members at every nesting level.
- Writer admission uses a stable advisory lock with a 30-second wait budget.
- Fetch-to-store paths capture expected records before network I/O and reject
  conflicting incoming IDs under the writer lock; unrelated IDs still merge.
- Genuine directory-sync errors must distinguish unpublished and already
  published outcomes; never undo visible data after uncertain durability.
- Rendered step targets escape source HTML before inserting trusted timers.
  Plain-text exports preserve source characters.
- Sync final export directories, persist Markdown assets before their notes,
  and preserve visible files after uncertain publication.
- Regressions use disposable local stores and synthetic recipes only.

## Documentation and releases
- Update `CHANGELOG.md` for user-visible changes.
- Release process: `README.md#release-process` (`just release-prepare`,
  `just release-notes`, `just release-draft`).
- Publishing: always `just clean-build` and `uv build` before
  `uv publish`; `uv publish` uploads whatever is in `dist/`
  (`README.md#publish-packages`).
- Files in `specs/` are ephemeral and for local consumption only (`specs/` is in
  `.gitignore`). Do not track or commit new ones; `specs/2026-01-22_access_token.md`
  and `specs/2026-10-27_subscribed_flag.md` were committed before and stay tracked.

## Commits and push
- Do not run `git commit` or `git push` unless the user explicitly asks.
