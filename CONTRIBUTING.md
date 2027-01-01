# Contributing to PrepGate

Thank you for looking. Read `CONSTITUTION.md` first: its rules are hard rules, and a change that breaks one is not merged.

## The rules that catch people out

- **Synthetic data only.** Never add a real file, a real export, or a real name tied to a real ID, in code, tests, fixtures, issues or screenshots. Make test data with `synth/`.
- **No raw value in a log, an error or a test name.** Log through `log_event` with a `LogEvent`. Raise `EngineError(ErrorCode.X)`. Never print an exception message from a data library, because it can hold a cell value.
- **No transform without a lineage event.**
- **Policy lives in `config/`, not in code.** Patterns, thresholds, gates, weights and the regulatory mapping are config files with a `version`.
- **Test first.** Write a test that fails, then the code, then make it pass. A behaviour change with no test that failed first is sent back.
- **No new dependency without asking.** Open an issue first. Only OSI-approved licences, pinned in the lock file.
- **Never the words** "compliant", "certified" or "guaranteed" in output, the pack or copy. A test enforces it.
- **Plain writing.** Short sentences. No em dashes.

## Set up

```bash
cd engine && uv sync --frozen
uv run pytest -m "not slow"
uv run ruff check . && uv run ruff format --check .
```

The same for `synth/`. `uv run pytest -m slow` runs the demo tapes and speed limits (about 10 minutes).

For the web app, from `web/`:

```bash
pnpm install --frozen-lockfile
pnpm lint && pnpm typecheck && pnpm test
```

Some web tests need a built app. `web/README.md` says how to run those.

## Pull requests

- One topic per pull request.
- Say what changed and why, which acceptance criterion or issue it answers, and the test that failed before your change.
- List any dependency change at the top, with its licence, and add it to `THIRD_PARTY.md`.
- CI must be green: engine tests and lint, slow tests, the engine image run with the network off, the web app, the generator, and the Presidio cross-check.
- The maintainer, or the coding agent that works for them, merges once CI is green and the review has nothing open.

By contributing you agree that your contribution is licensed under Apache-2.0, as section 5 of `LICENSE` says.
