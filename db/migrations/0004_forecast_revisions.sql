-- Forecast revisions: a challenge (or later, a revision agent) may produce a
-- new forecast row superseding an earlier one for the same contract. The
-- original row is preserved (append-only) so the value of the challenge is
-- measurable as Brier(p0) - Brier(p1). Scoring picks the latest pre-deadline
-- row, so a revision naturally becomes the scored forecast.
ALTER TABLE forecasts
  ADD COLUMN revision_of text REFERENCES forecasts(id);
