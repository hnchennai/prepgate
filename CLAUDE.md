# PrepGate: notes for agents

Read these first, in order:
1. `CONSTITUTION.md`: hard rules. A violation is a blocker.
2. `docs/specs/v0.1.md`: the spec. Business truth lives there.
3. `DESIGN.md`: look and feel, for UI work only.

Rules that are easy to miss:
- Synthetic data only. Never add real customer data, real names tied to real IDs, or a real export.
- Raw cell values never go into a log line, an error message, a test name or a commit message.
- Never print an exception's message from a data library. They can carry cell values. Log the exception type and an engine error code.
- No transform without a lineage event.
- Adding a dependency needs the maintainer's yes. List new ones, with licence, at the top of the PR.
- `git add` by explicit path. Never `git add -A` or `git add .`.
- No em dashes in copy, docs or PR text. Short plain sentences.

Engine commands (from `engine/`):
- `uv sync --frozen`
- `uv run pytest`
- `uv run ruff check . && uv run ruff format --check .`
