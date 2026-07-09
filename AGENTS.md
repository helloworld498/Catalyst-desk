# §1. NON-NEGOTIABLE PRINCIPLES

1. **Bitemporal everywhere.** Every fact row carries `event_time` (when true in the world) and `knowledge_time` (when we learned it). Every read path used by agents, backtests, or replay filters `WHERE knowledge_time <= :as_of`. No table is exempt. No "current value" tables.
2. **Append-only ledger.** No `UPDATE` or `DELETE` on any table in §4 marked `[LEDGER]`. Corrections are new rows with a later `knowledge_time` and `supersedes_id` pointing to the corrected row.
3. **Agents are stateless functions.** Typed input → LLM call → schema-validated output → logged. No agent frameworks (LangChain, LangGraph, CrewAI, AutoGen — all forbidden). No agent-to-agent messages. No memory objects.
4. **Orchestration is a state machine + job queue**, implemented in Postgres. Never an LLM.
5. **The generative layer proposes; deterministic code disposes.** Scoring, resolution, risk checks, and all control flow are plain Python with unit tests.
6. **Monolith.** One repo, one Python process type (worker), one FastAPI app, one Postgres. No microservices, no Redis, no Kafka, no vector DB, no Docker Compose stacks of services. A single `docker-compose.yml` with `app` + `postgres` is permitted.
7. **Replayability is the definition of done.** `python -m desk.replay --case <case_id> --as-of <ts>` must reproduce every input the agents saw. If a feature breaks replay, the feature is wrong.
8. **UTC everywhere.** All timestamps `timestamptz`, all generated in code as `datetime.now(timezone.utc)`. Market dates stored as `date` in exchange-local terms (US/Eastern trading day) with the column named `trading_date`.

# §12. EXPLICIT NON-GOALS FOR v0 (do not build; PRs adding these are closed)

Trading/broker code of any kind. Risk-gate service (v0 risk gate = human review state). Intraday trigger monitor (phase 1.5, separate spec). Expectation-gap analytics beyond the three derived option fields. RL/fine-tuning/training code. Vector search. Auth beyond a single shared bearer token on the API. Multi-tenancy. Kubernetes/Terraform. The pixel dashboard's logic (dash/ consumes GET /events; anything it needs that /events lacks is a pipeline PR, not a frontend workaround).
