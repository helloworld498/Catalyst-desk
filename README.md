# Catalyst Desk

Catalyst Desk is a bitemporal TMT catalyst research and forecasting system.

The v0 architecture is binding:

- One Python monolith.
- PostgreSQL ledger storage.
- Stateless LLM agents with schema-validated outputs.
- Deterministic orchestration, scoring, replay, and review flow.

## Local Setup

1. Copy `.env.example` to `.env` and fill in credentials.
2. Start PostgreSQL 16 and set `DATABASE_URL`.
3. Run migrations:

```powershell
uv run python -m desk.db.migrate
```

4. Seed the universe:

```powershell
uv run python -m desk.entities.seed
```

5. Run tests:

```powershell
uv run ruff check
uv run pytest
```
