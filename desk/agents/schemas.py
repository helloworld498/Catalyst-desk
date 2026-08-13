from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AgentInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    EVIDENCE: str = ""


class CaseTrigger(BaseModel):
    material: bool
    entity_ids: list[str]
    category: Literal[
        "earnings", "guidance", "regulatory", "product", "supply_chain", "dislocation"
    ]
    attribution: Literal["named", "transmitted", "flow", "unknown"]
    summary: str = Field(max_length=500)
    materiality_rationale: str = Field(max_length=1000)
    suggested_questions: list[str] = Field(max_length=5)

    @model_validator(mode="after")
    def entity_ids_required_when_material(self) -> CaseTrigger:
        if self.material and not self.entity_ids:
            raise ValueError("entity_ids must be non-empty when material=True")
        if not self.material and self.entity_ids:
            raise ValueError("entity_ids must be empty when material=False")
        return self


class Claim(BaseModel):
    text: str = Field(max_length=300)
    document_id: str
    quote_span: str = Field(max_length=200)


class EvidencePack(BaseModel):
    case_id: str
    claims: list[Claim] = Field(min_length=1, max_length=15)
    kpi_table: dict[str, str]
    consensus_context: str = Field(max_length=800)
    unresolved_questions: list[str] = Field(max_length=5)


class AutoResolutionSpec(BaseModel):
    source: Literal["polygon_eod", "fmp_earnings"]
    metric: Literal["close", "eps_actual", "revenue_actual"]
    operator: Literal["gt", "gte", "lt", "lte"]
    threshold: float
    observation_date: date

    @model_validator(mode="after")
    def source_matches_metric(self) -> AutoResolutionSpec:
        if self.source == "polygon_eod" and self.metric != "close":
            raise ValueError("polygon_eod supports only close")
        if self.source == "fmp_earnings" and self.metric == "close":
            raise ValueError("fmp_earnings does not support close")
        return self

    def canonical_criteria(self) -> str:
        labels = {
            "gt": "is greater than",
            "gte": "is greater than or equal to",
            "lt": "is less than",
            "lte": "is less than or equal to",
        }
        metric = {
            "close": "official EOD close",
            "eps_actual": "reported EPS actual",
            "revenue_actual": "reported revenue actual",
        }[self.metric]
        return (
            f"YES iff the {metric} for {self.observation_date.isoformat()} "
            f"{labels[self.operator]} {self.threshold:g}; otherwise NO."
        )

    def canonical_source(self) -> str:
        if self.source == "polygon_eod":
            return "Polygon EOD aggregate"
        return "Financial Modeling Prep earnings calendar"


class ForecastContractDraft(BaseModel):
    question: str = Field(max_length=300)
    resolution_criteria: str = Field(max_length=500)
    resolution_source: str = Field(max_length=200)
    deadline: datetime
    auto_resolution: AutoResolutionSpec | None = None

    @field_validator("deadline")
    @classmethod
    def deadline_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class ForecastOutput(BaseModel):
    contract: ForecastContractDraft
    probability: float | None = Field(default=None, gt=0, lt=1)
    abstained: bool = False
    abstain_reason: str | None = None
    scenarios: dict[str, float] = Field(default_factory=dict)
    evidence_document_ids: list[str]

    @model_validator(mode="after")
    def validate_probability_and_scenarios(self) -> ForecastOutput:
        if self.abstained == (self.probability is not None):
            raise ValueError("abstained XOR probability set")
        if self.abstained and not self.abstain_reason:
            raise ValueError("abstain_reason is required when abstained=True")
        if self.scenarios:
            total = sum(self.scenarios.values())
            if abs(total - 1.0) > 0.01:
                raise ValueError("scenario weights must sum to 1 +/- 0.01")
        return self


class CounterThesis(BaseModel):
    case_id: str
    strongest_contrary_evidence: list[Claim] = Field(min_length=1, max_length=5)
    flip_condition: str = Field(max_length=400)
    probability_adjustment_suggested: float | None = Field(default=None, ge=-0.3, le=0.3)
    verdict: Literal["stands", "weakened", "broken"]


class DislocationAssessment(BaseModel):
    case_id: str
    classification: Literal[
        "explained", "partially_explained", "unexplained", "market_transmission"
    ]
    fundamental_change: Literal["positive", "negative", "none_known", "uncertain"]
    consensus_change: Literal["positive", "negative", "none_observed", "unavailable"]
    thesis_impact: Literal["strengthened", "weakened", "unchanged", "uncertain"]
    urgency: Literal["routine", "elevated", "immediate"]
    most_likely_explanation: str = Field(max_length=800)
    supporting_evidence: list[Claim] = Field(min_length=1, max_length=8)
    contrary_explanation: str = Field(max_length=800)
    missing_evidence: list[str] = Field(max_length=5)
    invalidation_condition: str = Field(max_length=400)
    forecast_revision_recommended: bool


def normalize_ws(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def claims_in_model(model: BaseModel) -> list[Claim]:
    if isinstance(model, EvidencePack):
        return model.claims
    if isinstance(model, CounterThesis):
        return model.strongest_contrary_evidence
    if isinstance(model, DislocationAssessment):
        return model.supporting_evidence
    return []


def document_ids_in_model(model: BaseModel) -> set[str]:
    data = model.model_dump(mode="json")
    return _document_ids(data)


def _document_ids(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "document_id" and isinstance(child, str):
                found.add(child)
            elif key == "evidence_document_ids" and isinstance(child, list):
                found.update(item for item in child if isinstance(item, str))
            else:
                found.update(_document_ids(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_document_ids(child))
    return found


def verify_quote_spans(model: BaseModel, documents: dict[str, str]) -> None:
    for claim in claims_in_model(model):
        parsed_text = documents.get(claim.document_id)
        if parsed_text is None:
            raise ValueError(f"document_id does not exist: {claim.document_id}")
        if normalize_ws(claim.quote_span) not in normalize_ws(parsed_text):
            raise ValueError(f"quote_span not found in document: {claim.document_id}")
