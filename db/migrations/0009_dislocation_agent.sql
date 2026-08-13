ALTER TABLE agent_calls
  DROP CONSTRAINT agent_calls_agent_check;

ALTER TABLE agent_calls
  ADD CONSTRAINT agent_calls_agent_check CHECK (
    agent IN ('triage', 'research', 'forecast', 'challenge', 'dislocation')
  );
