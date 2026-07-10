-- Tighten forecasts to a true XOR between abstention and probability,
-- matching the Pydantic-level validation in desk/agents/schemas.py.
ALTER TABLE forecasts
  ADD CONSTRAINT forecasts_abstained_xor_probability
  CHECK (NOT (abstained AND probability IS NOT NULL));
