-- Version stamp on contract objects so v1 records stay readable when the
-- schemas evolve (migrations forward-only; old rows never rewritten).
ALTER TABLE forecast_contracts
  ADD COLUMN schema_version text NOT NULL DEFAULT 'v1';
ALTER TABLE forecasts
  ADD COLUMN schema_version text NOT NULL DEFAULT 'v1';
