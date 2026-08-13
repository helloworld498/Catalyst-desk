from __future__ import annotations

from datetime import UTC, datetime

import pytest

from desk.agents.schemas import (
    AutoResolutionSpec,
    CaseTrigger,
    Claim,
    CounterThesis,
    DislocationAssessment,
    EvidencePack,
    ForecastContractDraft,
    ForecastOutput,
    verify_quote_spans,
)


def test_section_7_models_round_trip():
    trigger = CaseTrigger(
        material=True,
        entity_ids=["entity1"],
        category="earnings",
        attribution="named",
        summary="summary",
        materiality_rationale="rationale",
        suggested_questions=["question"],
    )
    assert CaseTrigger.model_validate_json(trigger.model_dump_json()) == trigger

    claim = Claim(text="claim", document_id="doc1", quote_span="raised guidance")
    evidence = EvidencePack(
        case_id="case1",
        claims=[claim],
        kpi_table={"revenue": "$1"},
        consensus_context="context",
        unresolved_questions=[],
    )
    assert EvidencePack.model_validate_json(evidence.model_dump_json()) == evidence

    forecast = ForecastOutput(
        contract=ForecastContractDraft(
            question="Will guidance be raised?",
            resolution_criteria="Company raises guidance.",
            resolution_source="filing",
            deadline=datetime(2026, 7, 30, tzinfo=UTC),
            auto_resolution=AutoResolutionSpec(
                source="polygon_eod",
                metric="close",
                operator="gt",
                threshold=100,
                observation_date=datetime(2026, 7, 23, tzinfo=UTC).date(),
            ),
        ),
        probability=0.6,
        scenarios={"base": 1.0},
        evidence_document_ids=["doc1"],
    )
    assert ForecastOutput.model_validate_json(forecast.model_dump_json()) == forecast
    assert forecast.contract.auto_resolution is not None
    assert (
        forecast.contract.auto_resolution.canonical_criteria()
        == "YES iff the official EOD close for 2026-07-23 is greater than 100; "
        "otherwise NO."
    )

    counter = CounterThesis(
        case_id="case1",
        strongest_contrary_evidence=[claim],
        flip_condition="new filing",
        probability_adjustment_suggested=-0.1,
        verdict="weakened",
    )
    assert CounterThesis.model_validate_json(counter.model_dump_json()) == counter

    dislocation = DislocationAssessment(
        case_id="case1",
        classification="partially_explained",
        fundamental_change="uncertain",
        consensus_change="none_observed",
        thesis_impact="uncertain",
        urgency="immediate",
        most_likely_explanation="The stored filing explains part of the decline.",
        supporting_evidence=[claim],
        contrary_explanation="The move may be broad market transmission.",
        missing_evidence=["Contemporaneous news"],
        invalidation_condition="A stored estimate cut larger than 10%.",
        forecast_revision_recommended=False,
    )
    assert DislocationAssessment.model_validate_json(
        dislocation.model_dump_json()
    ) == dislocation


def test_forecast_validators_fire():
    contract = ForecastContractDraft(
        question="Will guidance be raised?",
        resolution_criteria="Company raises guidance.",
        resolution_source="filing",
        deadline=datetime(2026, 7, 30, tzinfo=UTC),
    )
    with pytest.raises(ValueError):
        ForecastOutput(contract=contract, probability=0.5, abstained=True, evidence_document_ids=[])
    with pytest.raises(ValueError):
        ForecastOutput(
            contract=contract,
            probability=0.5,
            scenarios={"a": 0.2, "b": 0.2},
            evidence_document_ids=[],
        )
    with pytest.raises(ValueError):
        AutoResolutionSpec(
            source="polygon_eod",
            metric="eps_actual",
            operator="gt",
            threshold=1,
            observation_date=datetime(2026, 7, 23, tzinfo=UTC).date(),
        )


def test_quote_span_check_via_fixture_doc():
    claim = Claim(text="claim", document_id="doc1", quote_span="raised guidance")
    evidence = EvidencePack(
        case_id="case1",
        claims=[claim],
        kpi_table={},
        consensus_context="context",
        unresolved_questions=[],
    )
    verify_quote_spans(evidence, {"doc1": "The company raised   guidance today."})
    with pytest.raises(ValueError):
        verify_quote_spans(evidence, {"doc1": "No matching text."})
