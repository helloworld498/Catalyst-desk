CREATE TABLE dislocation_signals (
  id text PRIMARY KEY,
  entity_id text NOT NULL REFERENCES entities(id),
  case_id text REFERENCES cases(id),
  document_id text NOT NULL REFERENCES documents(id),
  trading_date date NOT NULL,
  event_time timestamptz NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  signal_version text NOT NULL,
  trigger_reasons text[] NOT NULL,
  direction text NOT NULL CHECK (direction IN ('up', 'down')),
  close numeric NOT NULL,
  prior_close numeric NOT NULL,
  daily_return numeric NOT NULL,
  trailing_volatility numeric NOT NULL,
  sigma_move numeric NOT NULL,
  benchmark_return numeric,
  excess_return numeric,
  volume_ratio_20d numeric,
  five_day_return numeric,
  drawdown_20d numeric,
  drawdown_60d numeric,
  lookback_returns int NOT NULL,
  source_snapshot_ids text[] NOT NULL,
  supersedes_id text REFERENCES dislocation_signals(id),
  CHECK (knowledge_time >= event_time)
);

CREATE UNIQUE INDEX dislocation_signals_entity_date_version_idx
  ON dislocation_signals (entity_id, trading_date, signal_version);
CREATE INDEX dislocation_signals_case_knowledge_idx
  ON dislocation_signals (case_id, knowledge_time);
CREATE INDEX dislocation_signals_entity_event_idx
  ON dislocation_signals (entity_id, event_time);

CREATE TRIGGER dislocation_signals_forbid_mutation
  BEFORE UPDATE OR DELETE ON dislocation_signals
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
