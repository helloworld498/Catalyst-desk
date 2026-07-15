CREATE TABLE macro_events (
  id text PRIMARY KEY,
  event_type text NOT NULL CHECK (event_type IN ('cpi', 'fomc', 'jobs')),
  event_name text NOT NULL,
  event_time timestamptz NOT NULL,
  source_url text NOT NULL,
  details jsonb NOT NULL DEFAULT '{}'::jsonb,
  knowledge_time timestamptz NOT NULL DEFAULT now(),
  supersedes_id text REFERENCES macro_events(id)
);
CREATE INDEX macro_events_time_knowledge_idx
  ON macro_events (event_time, knowledge_time);
CREATE TRIGGER macro_events_forbid_mutation
  BEFORE UPDATE OR DELETE ON macro_events
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

INSERT INTO macro_events (
  id, event_type, event_name, event_time, source_url, details
) VALUES
  (
    'macro_fomc_20260729', 'fomc', 'FOMC policy decision',
    '2026-07-29T18:00:00Z',
    'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm',
    '{"meeting_start":"2026-07-28","meeting_end":"2026-07-29"}'::jsonb
  ),
  (
    'macro_jobs_20260807', 'jobs', 'Employment Situation for July 2026',
    '2026-08-07T12:30:00Z',
    'https://www.bls.gov/ces/publications/news-release-schedule.htm',
    '{"reference_month":"2026-07"}'::jsonb
  ),
  (
    'macro_cpi_20260812', 'cpi', 'Consumer Price Index for July 2026',
    '2026-08-12T12:30:00Z',
    'https://www.bls.gov/schedule/news_release/cpi.htm',
    '{"reference_month":"2026-07"}'::jsonb
  ),
  (
    'macro_jobs_20260904', 'jobs', 'Employment Situation for August 2026',
    '2026-09-04T12:30:00Z',
    'https://www.bls.gov/ces/publications/news-release-schedule.htm',
    '{"reference_month":"2026-08"}'::jsonb
  ),
  (
    'macro_cpi_20260911', 'cpi', 'Consumer Price Index for August 2026',
    '2026-09-11T12:30:00Z',
    'https://www.bls.gov/schedule/news_release/cpi.htm',
    '{"reference_month":"2026-08"}'::jsonb
  ),
  (
    'macro_fomc_20260916', 'fomc', 'FOMC policy decision and projections',
    '2026-09-16T18:00:00Z',
    'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm',
    '{"meeting_start":"2026-09-15","meeting_end":"2026-09-16","projections":true}'::jsonb
  ),
  (
    'macro_jobs_20261002', 'jobs', 'Employment Situation for September 2026',
    '2026-10-02T12:30:00Z',
    'https://www.bls.gov/ces/publications/news-release-schedule.htm',
    '{"reference_month":"2026-09"}'::jsonb
  ),
  (
    'macro_cpi_20261014', 'cpi', 'Consumer Price Index for September 2026',
    '2026-10-14T12:30:00Z',
    'https://www.bls.gov/schedule/news_release/cpi.htm',
    '{"reference_month":"2026-09"}'::jsonb
  ),
  (
    'macro_fomc_20261028', 'fomc', 'FOMC policy decision',
    '2026-10-28T18:00:00Z',
    'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm',
    '{"meeting_start":"2026-10-27","meeting_end":"2026-10-28"}'::jsonb
  ),
  (
    'macro_jobs_20261106', 'jobs', 'Employment Situation for October 2026',
    '2026-11-06T13:30:00Z',
    'https://www.bls.gov/ces/publications/news-release-schedule.htm',
    '{"reference_month":"2026-10"}'::jsonb
  ),
  (
    'macro_cpi_20261110', 'cpi', 'Consumer Price Index for October 2026',
    '2026-11-10T13:30:00Z',
    'https://www.bls.gov/schedule/news_release/cpi.htm',
    '{"reference_month":"2026-10"}'::jsonb
  ),
  (
    'macro_jobs_20261204', 'jobs', 'Employment Situation for November 2026',
    '2026-12-04T13:30:00Z',
    'https://www.bls.gov/ces/publications/news-release-schedule.htm',
    '{"reference_month":"2026-11"}'::jsonb
  ),
  (
    'macro_fomc_20261209', 'fomc', 'FOMC policy decision and projections',
    '2026-12-09T19:00:00Z',
    'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm',
    '{"meeting_start":"2026-12-08","meeting_end":"2026-12-09","projections":true}'::jsonb
  ),
  (
    'macro_cpi_20261210', 'cpi', 'Consumer Price Index for November 2026',
    '2026-12-10T13:30:00Z',
    'https://www.bls.gov/schedule/news_release/cpi.htm',
    '{"reference_month":"2026-11"}'::jsonb
  );
