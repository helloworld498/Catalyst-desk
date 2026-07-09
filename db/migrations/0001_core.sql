-- ============ LEDGER GUARDS ============
CREATE OR REPLACE FUNCTION forbid_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'ledger table % is append-only; DELETE is forbidden', TG_TABLE_NAME;
  END IF;

  IF TG_TABLE_NAME = 'documents' THEN
    IF OLD.parsed_text IS NULL
       AND OLD.parser_version IS NULL
       AND NEW.parsed_text IS NOT NULL
       AND NEW.parser_version IS NOT NULL
       AND (to_jsonb(NEW) - '{parsed_text,parser_version}'::text[])
           = (to_jsonb(OLD) - '{parsed_text,parser_version}'::text[]) THEN
      RETURN NEW;
    END IF;
  END IF;

  IF TG_TABLE_NAME = 'forecast_contracts' THEN
    IF (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status') THEN
      RETURN NEW;
    END IF;
  END IF;

  RAISE EXCEPTION 'ledger table % is append-only; UPDATE is forbidden', TG_TABLE_NAME;
END;
$$;

-- ============ ENTITIES ============
CREATE TABLE entities (
  id text PRIMARY KEY,
  name text NOT NULL,
  cik text,
  primary_ticker text NOT NULL,
  sector text NOT NULL DEFAULT 'TMT',
  valid_from timestamptz NOT NULL,
  valid_to timestamptz,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  supersedes_id text REFERENCES entities(id)
);
CREATE TRIGGER entities_forbid_mutation
  BEFORE UPDATE OR DELETE ON entities
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE entity_aliases (
  id text PRIMARY KEY,
  entity_id text NOT NULL REFERENCES entities(id),
  namespace text NOT NULL CHECK (namespace IN ('ticker','cik','polygon','fmp','edgar')),
  value text NOT NULL,
  valid_from timestamptz NOT NULL,
  valid_to timestamptz,
  knowledge_time timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX entity_aliases_namespace_value_valid_from_idx
  ON entity_aliases (namespace, value, valid_from);
CREATE TRIGGER entity_aliases_forbid_mutation
  BEFORE UPDATE OR DELETE ON entity_aliases
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ============ EVIDENCE LEDGER ============
CREATE TABLE documents (
  id text PRIMARY KEY,
  entity_id text REFERENCES entities(id),
  source_type text NOT NULL CHECK (source_type IN
    ('edgar_filing','press_release','transcript','news','vendor_note','manual')),
  source_url text NOT NULL,
  publisher_time timestamptz,
  retrieved_time timestamptz NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  content_sha256 text NOT NULL,
  raw_bytes bytea NOT NULL,
  parser_version text,
  parsed_text text,
  meta jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE UNIQUE INDEX documents_content_sha256_idx ON documents (content_sha256);
CREATE INDEX documents_entity_id_publisher_time_idx ON documents (entity_id, publisher_time);
CREATE INDEX documents_fts
  ON documents USING gin (to_tsvector('english', coalesce(parsed_text,'')));
CREATE TRIGGER documents_forbid_mutation
  BEFORE UPDATE OR DELETE ON documents
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ============ MARKET SNAPSHOTS ============
CREATE TABLE price_snapshots (
  id text PRIMARY KEY,
  entity_id text NOT NULL REFERENCES entities(id),
  trading_date date NOT NULL,
  open numeric,
  high numeric,
  low numeric,
  close numeric,
  volume bigint,
  vwap numeric,
  source text NOT NULL DEFAULT 'polygon',
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  raw jsonb NOT NULL
);
CREATE UNIQUE INDEX price_snapshots_entity_date_knowledge_idx
  ON price_snapshots (entity_id, trading_date, knowledge_time);
CREATE TRIGGER price_snapshots_forbid_mutation
  BEFORE UPDATE OR DELETE ON price_snapshots
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE option_surface_snapshots (
  id text PRIMARY KEY,
  entity_id text NOT NULL REFERENCES entities(id),
  trading_date date NOT NULL,
  atm_iv_30d numeric,
  implied_move_next_earnings numeric,
  put_call_oi_ratio numeric,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  raw jsonb NOT NULL
);
CREATE UNIQUE INDEX option_surface_snapshots_entity_date_knowledge_idx
  ON option_surface_snapshots (entity_id, trading_date, knowledge_time);
CREATE TRIGGER option_surface_snapshots_forbid_mutation
  BEFORE UPDATE OR DELETE ON option_surface_snapshots
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE consensus_snapshots (
  id text PRIMARY KEY,
  entity_id text NOT NULL REFERENCES entities(id),
  as_of_date date NOT NULL,
  metric text NOT NULL CHECK (metric IN
    ('eps_next_q','revenue_next_q','eps_fy','revenue_fy','price_target')),
  fiscal_period text,
  mean numeric,
  median numeric,
  high numeric,
  low numeric,
  n_analysts int,
  source text NOT NULL DEFAULT 'fmp',
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  raw jsonb NOT NULL
);
CREATE UNIQUE INDEX consensus_snapshots_entity_date_metric_period_knowledge_idx
  ON consensus_snapshots (entity_id, as_of_date, metric, fiscal_period, knowledge_time);
CREATE TRIGGER consensus_snapshots_forbid_mutation
  BEFORE UPDATE OR DELETE ON consensus_snapshots
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ============ CASES & PIPELINE ============
CREATE TABLE cases (
  id text PRIMARY KEY,
  entity_id text REFERENCES entities(id),
  category text NOT NULL CHECK (category IN
    ('earnings','guidance','regulatory','product','supply_chain','dislocation')),
  state text NOT NULL,
  trigger_document_id text REFERENCES documents(id),
  opened_at timestamptz NOT NULL DEFAULT now(),
  closed_at timestamptz,
  policy_version text NOT NULL DEFAULT 'v0'
);

CREATE TABLE case_events (
  id text PRIMARY KEY,
  case_id text NOT NULL REFERENCES cases(id),
  seq bigint GENERATED ALWAYS AS IDENTITY,
  event_type text NOT NULL,
  actor text NOT NULL,
  payload jsonb NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX case_events_case_id_seq_idx ON case_events (case_id, seq);
CREATE INDEX case_events_knowledge_time_idx ON case_events (knowledge_time);
CREATE TRIGGER case_events_forbid_mutation
  BEFORE UPDATE OR DELETE ON case_events
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE agent_calls (
  id text PRIMARY KEY,
  case_id text REFERENCES cases(id),
  agent text NOT NULL CHECK (agent IN ('triage','research','forecast','challenge')),
  model_id text NOT NULL,
  prompt_sha256 text NOT NULL,
  prompt_text text NOT NULL,
  input_json jsonb NOT NULL,
  output_json jsonb,
  valid boolean NOT NULL,
  error text,
  input_tokens int,
  output_tokens int,
  cost_usd numeric,
  latency_ms int,
  knowledge_time timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER agent_calls_forbid_mutation
  BEFORE UPDATE OR DELETE ON agent_calls
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE forecast_contracts (
  id text PRIMARY KEY,
  case_id text NOT NULL REFERENCES cases(id),
  question text NOT NULL,
  resolution_criteria text NOT NULL,
  resolution_source text NOT NULL,
  deadline timestamptz NOT NULL,
  created_from_agent_call text REFERENCES agent_calls(id),
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved','voided'))
);
CREATE TRIGGER forecast_contracts_forbid_mutation
  BEFORE UPDATE OR DELETE ON forecast_contracts
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE forecasts (
  id text PRIMARY KEY,
  contract_id text NOT NULL REFERENCES forecast_contracts(id),
  probability numeric CHECK (probability > 0 AND probability < 1),
  abstained boolean NOT NULL DEFAULT false,
  abstain_reason text,
  scenario_json jsonb,
  evidence_document_ids text[] NOT NULL DEFAULT '{}',
  agent_call_id text REFERENCES agent_calls(id),
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  CHECK (abstained OR probability IS NOT NULL)
);
CREATE TRIGGER forecasts_forbid_mutation
  BEFORE UPDATE OR DELETE ON forecasts
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE resolutions (
  id text PRIMARY KEY,
  contract_id text NOT NULL REFERENCES forecast_contracts(id),
  outcome boolean,
  voided boolean NOT NULL DEFAULT false,
  void_reason text,
  resolution_document_id text REFERENCES documents(id),
  resolved_by text NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX resolutions_contract_id_idx ON resolutions (contract_id);
CREATE TRIGGER resolutions_forbid_mutation
  BEFORE UPDATE OR DELETE ON resolutions
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE scores (
  id text PRIMARY KEY,
  contract_id text NOT NULL REFERENCES forecast_contracts(id),
  forecast_id text NOT NULL REFERENCES forecasts(id),
  brier numeric NOT NULL,
  log_score numeric NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER scores_forbid_mutation
  BEFORE UPDATE OR DELETE ON scores
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ============ JOB QUEUE ============
CREATE TABLE jobs (
  id text PRIMARY KEY,
  job_type text NOT NULL,
  payload jsonb NOT NULL,
  state text NOT NULL DEFAULT 'queued'
    CHECK (state IN ('queued','running','done','failed','dead')),
  attempts int NOT NULL DEFAULT 0,
  max_attempts int NOT NULL DEFAULT 3,
  run_after timestamptz NOT NULL DEFAULT now(),
  locked_by text,
  locked_at timestamptz,
  last_error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
CREATE INDEX jobs_state_run_after_idx ON jobs (state, run_after);
