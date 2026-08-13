INSERT INTO documents (
  id, source_type, source_url, publisher_time, retrieved_time,
  knowledge_time, content_sha256, raw_bytes, parsed_text, parser_version, meta
) VALUES (
  'doc_fixture', 'manual', 'fixture://doc', '2026-07-09T13:00:00Z',
  '2026-07-09T13:01:00Z', '2026-07-09T13:01:00Z',
  'fixturehash', decode('66697874757265', 'hex'),
  'Revenue guide was raised by management.', 'fixture-parser', '{}'::jsonb
);

INSERT INTO cases (
  id, category, state, trigger_document_id, opened_at, policy_version,
  event_time, knowledge_time
) VALUES (
  'TMT-20260709-EARNINGS-01', 'earnings', 'FORECASTED', 'doc_fixture',
  '2026-07-09T13:02:00Z', 'v0', '2026-07-09T13:02:00Z',
  '2026-07-09T13:02:00Z'
);

INSERT INTO case_events (id, case_id, event_type, actor, payload, knowledge_time)
VALUES
  ('evt_fixture_1', 'TMT-20260709-EARNINGS-01', 'state_change', 'system',
   '{"from": null, "to": "TRIGGERED"}'::jsonb, '2026-07-09T13:02:00Z'),
  ('evt_fixture_2', 'TMT-20260709-EARNINGS-01', 'agent_output', 'forecast',
   '{"document_id": "doc_fixture"}'::jsonb, '2026-07-09T13:03:00Z');

INSERT INTO agent_calls (
  id, case_id, agent, model_id, prompt_sha256, prompt_text, input_json,
  output_json, valid, knowledge_time
) VALUES (
  'call_fixture', 'TMT-20260709-EARNINGS-01', 'forecast', 'fixture-model',
  'prompthash', 'prompt', '{"document_id": "doc_fixture"}'::jsonb,
  '{"evidence_document_ids": ["doc_fixture"]}'::jsonb, true,
  '2026-07-09T13:03:00Z'
);

INSERT INTO forecast_contracts (
  id, case_id, question, resolution_criteria, resolution_source, deadline,
  created_from_agent_call, knowledge_time, status
) VALUES (
  'contract_fixture', 'TMT-20260709-EARNINGS-01',
  'Will guidance be raised?', 'Company raises guidance.', 'Company filing',
  '2026-07-30T20:00:00Z', 'call_fixture', '2026-07-09T13:04:00Z', 'open'
);

INSERT INTO forecasts (
  id, contract_id, probability, abstained, scenario_json, evidence_document_ids,
  agent_call_id, knowledge_time
) VALUES (
  'forecast_fixture', 'contract_fixture', 0.62, false,
  '{"base": 1.0}'::jsonb, ARRAY['doc_fixture'], 'call_fixture',
  '2026-07-09T13:05:00Z'
);
