ALTER TABLE forecast_contracts
  ADD COLUMN auto_resolution_spec jsonb;

ALTER TABLE resolutions
  ADD COLUMN evidence_json jsonb;

