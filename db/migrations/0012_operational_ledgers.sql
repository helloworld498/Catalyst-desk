CREATE TABLE source_runs (
  id text PRIMARY KEY,
  run_id text NOT NULL,
  source text NOT NULL,
  status text NOT NULL CHECK (status IN ('started', 'succeeded', 'failed')),
  event_time timestamptz NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz NOT NULL,
  finished_at timestamptz,
  metrics jsonb NOT NULL DEFAULT '{}'::jsonb,
  error text,
  policy_version text NOT NULL,
  supersedes_id text REFERENCES source_runs(id)
);
CREATE INDEX source_runs_source_event_idx
  ON source_runs (source, event_time, knowledge_time);
CREATE INDEX source_runs_run_id_idx ON source_runs (run_id, knowledge_time);
CREATE TRIGGER source_runs_forbid_mutation
  BEFORE UPDATE OR DELETE ON source_runs
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE job_events (
  id text PRIMARY KEY,
  job_id text NOT NULL REFERENCES jobs(id),
  job_type text NOT NULL,
  event_type text NOT NULL CHECK (
    event_type IN ('queued', 'claimed', 'retry_scheduled', 'completed', 'dead', 'reaped')
  ),
  event_time timestamptz NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  supersedes_id text REFERENCES job_events(id)
);
CREATE INDEX job_events_job_knowledge_idx
  ON job_events (job_id, knowledge_time);
CREATE INDEX job_events_type_event_idx
  ON job_events (job_type, event_time);
CREATE TRIGGER job_events_forbid_mutation
  BEFORE UPDATE OR DELETE ON job_events
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE health_reports (
  id text PRIMARY KEY,
  event_time timestamptz NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL CHECK (status IN ('healthy', 'degraded')),
  policy_version text NOT NULL,
  fingerprint text NOT NULL,
  checks jsonb NOT NULL,
  source_row_ids text[] NOT NULL DEFAULT '{}',
  supersedes_id text REFERENCES health_reports(id)
);
CREATE INDEX health_reports_event_idx ON health_reports (event_time, knowledge_time);
CREATE TRIGGER health_reports_forbid_mutation
  BEFORE UPDATE OR DELETE ON health_reports
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE operational_alerts (
  id text PRIMARY KEY,
  event_time timestamptz NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  alert_type text NOT NULL,
  status text NOT NULL CHECK (status IN ('open', 'recovered')),
  severity text NOT NULL CHECK (severity IN ('warning', 'critical')),
  fingerprint text NOT NULL,
  message text NOT NULL,
  payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  policy_version text NOT NULL,
  supersedes_id text REFERENCES operational_alerts(id)
);
CREATE INDEX operational_alerts_event_idx
  ON operational_alerts (event_time, knowledge_time);
CREATE TRIGGER operational_alerts_forbid_mutation
  BEFORE UPDATE OR DELETE ON operational_alerts
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE operational_alert_deliveries (
  id text PRIMARY KEY,
  alert_id text NOT NULL REFERENCES operational_alerts(id),
  channel text NOT NULL,
  event_time timestamptz NOT NULL,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  supersedes_id text REFERENCES operational_alert_deliveries(id),
  UNIQUE (alert_id, channel)
);
CREATE TRIGGER operational_alert_deliveries_forbid_mutation
  BEFORE UPDATE OR DELETE ON operational_alert_deliveries
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
