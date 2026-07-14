-- Push-alert dedupe ledger. The Telegram notifier tails case_events and
-- records each event it has alerted on; the primary key makes delivery
-- exactly-once no matter how often the job runs. Append-only like the
-- other ledgers so the send history is tamper-evident.
CREATE TABLE alerts_sent (
  case_event_id text PRIMARY KEY REFERENCES case_events(id),
  channel text NOT NULL,
  sent_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER alerts_sent_forbid_mutation
  BEFORE UPDATE OR DELETE ON alerts_sent
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
