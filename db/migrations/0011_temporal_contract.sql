-- One-time legacy backfill for the explicit temporal contract. New writes
-- supply semantic event times; event_time_inferred identifies reconstructed
-- history where the original schema did not retain one.

ALTER TABLE entities
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false;
ALTER TABLE entities DISABLE TRIGGER entities_forbid_mutation;
UPDATE entities SET event_time = valid_from;
ALTER TABLE entities ENABLE TRIGGER entities_forbid_mutation;
ALTER TABLE entities ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE entities ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE entity_aliases
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES entity_aliases(id);
ALTER TABLE entity_aliases DISABLE TRIGGER entity_aliases_forbid_mutation;
UPDATE entity_aliases SET event_time = valid_from;
ALTER TABLE entity_aliases ENABLE TRIGGER entity_aliases_forbid_mutation;
ALTER TABLE entity_aliases ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE entity_aliases ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE documents
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES documents(id);
ALTER TABLE documents DISABLE TRIGGER documents_forbid_mutation;
UPDATE documents
SET event_time = COALESCE(publisher_time, retrieved_time),
    event_time_inferred = publisher_time IS NULL;
ALTER TABLE documents ENABLE TRIGGER documents_forbid_mutation;
ALTER TABLE documents ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE documents ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE price_snapshots
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES price_snapshots(id);
ALTER TABLE price_snapshots DISABLE TRIGGER price_snapshots_forbid_mutation;
UPDATE price_snapshots
SET event_time = (trading_date::timestamp + time '16:00')
                   AT TIME ZONE 'America/New_York',
    event_time_inferred = true;
ALTER TABLE price_snapshots ENABLE TRIGGER price_snapshots_forbid_mutation;
ALTER TABLE price_snapshots ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE price_snapshots ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE option_surface_snapshots
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES option_surface_snapshots(id);
ALTER TABLE option_surface_snapshots DISABLE TRIGGER option_surface_snapshots_forbid_mutation;
UPDATE option_surface_snapshots
SET event_time = (trading_date::timestamp + time '16:00')
                   AT TIME ZONE 'America/New_York',
    event_time_inferred = true;
ALTER TABLE option_surface_snapshots ENABLE TRIGGER option_surface_snapshots_forbid_mutation;
ALTER TABLE option_surface_snapshots ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE option_surface_snapshots ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE consensus_snapshots
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES consensus_snapshots(id);
ALTER TABLE consensus_snapshots DISABLE TRIGGER consensus_snapshots_forbid_mutation;
UPDATE consensus_snapshots
SET event_time = (as_of_date::timestamp + time '16:00')
                   AT TIME ZONE 'America/New_York',
    event_time_inferred = true;
ALTER TABLE consensus_snapshots ENABLE TRIGGER consensus_snapshots_forbid_mutation;
ALTER TABLE consensus_snapshots ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE consensus_snapshots ALTER COLUMN event_time SET DEFAULT now();

-- cases and jobs are mutable control projections. They still carry temporal
-- columns; their complete transition history is written to case_events and
-- job_events respectively.
ALTER TABLE cases
  ADD COLUMN event_time timestamptz,
  ADD COLUMN knowledge_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES cases(id);
UPDATE cases SET event_time = opened_at, knowledge_time = opened_at;
ALTER TABLE cases ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE cases ALTER COLUMN event_time SET DEFAULT now();
ALTER TABLE cases ALTER COLUMN knowledge_time SET NOT NULL;
ALTER TABLE cases ALTER COLUMN knowledge_time SET DEFAULT now();

ALTER TABLE case_events
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES case_events(id);
ALTER TABLE case_events DISABLE TRIGGER case_events_forbid_mutation;
UPDATE case_events SET event_time = knowledge_time, event_time_inferred = true;
ALTER TABLE case_events ENABLE TRIGGER case_events_forbid_mutation;
ALTER TABLE case_events ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE case_events ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE agent_calls
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES agent_calls(id),
  ADD COLUMN prompt_version text NOT NULL DEFAULT 'legacy',
  ADD COLUMN output_schema_version text NOT NULL DEFAULT 'legacy',
  ADD COLUMN policy_version text NOT NULL DEFAULT 'v0',
  ADD COLUMN model_config_sha256 text NOT NULL DEFAULT 'legacy',
  ADD COLUMN input_manifest jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE agent_calls DISABLE TRIGGER agent_calls_forbid_mutation;
UPDATE agent_calls SET event_time = knowledge_time, event_time_inferred = true;
ALTER TABLE agent_calls ENABLE TRIGGER agent_calls_forbid_mutation;
ALTER TABLE agent_calls ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE agent_calls ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE forecast_contracts
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES forecast_contracts(id),
  ADD COLUMN policy_version text NOT NULL DEFAULT 'v0';
ALTER TABLE forecast_contracts DISABLE TRIGGER forecast_contracts_forbid_mutation;
UPDATE forecast_contracts fc
SET event_time = COALESCE(ac.event_time, fc.knowledge_time),
    event_time_inferred = true
FROM agent_calls ac
WHERE ac.id = fc.created_from_agent_call;
UPDATE forecast_contracts
SET event_time = knowledge_time, event_time_inferred = true
WHERE event_time IS NULL;
ALTER TABLE forecast_contracts ENABLE TRIGGER forecast_contracts_forbid_mutation;
ALTER TABLE forecast_contracts ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE forecast_contracts ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE forecasts
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES forecasts(id),
  ADD COLUMN policy_version text NOT NULL DEFAULT 'v0';
ALTER TABLE forecasts DISABLE TRIGGER forecasts_forbid_mutation;
UPDATE forecasts f
SET event_time = COALESCE(ac.event_time, f.knowledge_time),
    event_time_inferred = true
FROM agent_calls ac
WHERE ac.id = f.agent_call_id;
UPDATE forecasts
SET event_time = knowledge_time, event_time_inferred = true
WHERE event_time IS NULL;
ALTER TABLE forecasts ENABLE TRIGGER forecasts_forbid_mutation;
ALTER TABLE forecasts ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE forecasts ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE resolutions
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES resolutions(id),
  ADD COLUMN resolver_version text NOT NULL DEFAULT 'legacy';
ALTER TABLE resolutions DISABLE TRIGGER resolutions_forbid_mutation;
UPDATE resolutions SET event_time = knowledge_time, event_time_inferred = true;
ALTER TABLE resolutions ENABLE TRIGGER resolutions_forbid_mutation;
ALTER TABLE resolutions ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE resolutions ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE scores
  ADD COLUMN event_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES scores(id),
  ADD COLUMN scoring_version text NOT NULL DEFAULT 'legacy';
ALTER TABLE scores DISABLE TRIGGER scores_forbid_mutation;
UPDATE scores s
SET event_time = COALESCE(r.event_time, s.knowledge_time),
    event_time_inferred = true
FROM resolutions r
WHERE r.contract_id = s.contract_id;
UPDATE scores
SET event_time = knowledge_time, event_time_inferred = true
WHERE event_time IS NULL;
ALTER TABLE scores ENABLE TRIGGER scores_forbid_mutation;
ALTER TABLE scores ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE scores ALTER COLUMN event_time SET DEFAULT now();

ALTER TABLE alerts_sent
  ADD COLUMN event_time timestamptz,
  ADD COLUMN knowledge_time timestamptz,
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false,
  ADD COLUMN supersedes_id text REFERENCES alerts_sent(case_event_id);
ALTER TABLE alerts_sent DISABLE TRIGGER alerts_sent_forbid_mutation;
UPDATE alerts_sent
SET event_time = sent_at, knowledge_time = sent_at, event_time_inferred = true;
ALTER TABLE alerts_sent ENABLE TRIGGER alerts_sent_forbid_mutation;
ALTER TABLE alerts_sent ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE alerts_sent ALTER COLUMN event_time SET DEFAULT now();
ALTER TABLE alerts_sent ALTER COLUMN knowledge_time SET NOT NULL;
ALTER TABLE alerts_sent ALTER COLUMN knowledge_time SET DEFAULT now();

ALTER TABLE macro_events
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false;
ALTER TABLE dislocation_signals
  ADD COLUMN event_time_inferred boolean NOT NULL DEFAULT false;

ALTER TABLE jobs
  ADD COLUMN event_time timestamptz,
  ADD COLUMN knowledge_time timestamptz;
UPDATE jobs SET event_time = created_at, knowledge_time = created_at;
ALTER TABLE jobs ALTER COLUMN event_time SET NOT NULL;
ALTER TABLE jobs ALTER COLUMN event_time SET DEFAULT now();
ALTER TABLE jobs ALTER COLUMN knowledge_time SET NOT NULL;
ALTER TABLE jobs ALTER COLUMN knowledge_time SET DEFAULT now();
