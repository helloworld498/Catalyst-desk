from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from typing import Any

from desk.db.pool import connection
from desk.ledger.hashing import sha256_hex


def parse_as_of(value: str | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise ValueError("--as-of must include a timezone")
    return parsed.astimezone(UTC)


def dumps(obj: Any) -> str:
    return json.dumps(obj, default=str, sort_keys=True)


def collect_document_ids(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"document_id", "new_document_id"} and isinstance(child, str):
                found.add(child)
            elif key in {"document_ids", "evidence_document_ids"} and isinstance(child, list):
                found.update(item for item in child if isinstance(item, str))
            else:
                found.update(collect_document_ids(child))
    elif isinstance(value, list):
        for child in value:
            found.update(collect_document_ids(child))
    return found


def replay(case_id: str, as_of: datetime) -> int:
    missing = False
    with connection() as conn:
        case = conn.execute(
            "SELECT * FROM cases WHERE id = %s AND knowledge_time <= %s",
            (case_id, as_of),
        ).fetchone()
        if case is None:
            print(f"case missing: {case_id}")
            return 1
        case_row = dict(case)
        state_at_cutoff = conn.execute(
            """
            SELECT payload->>'to' AS state
            FROM case_events
            WHERE case_id = %s AND event_type = 'state_change'
              AND knowledge_time <= %s
            ORDER BY knowledge_time DESC, seq DESC
            LIMIT 1
            """,
            (case_id, as_of),
        ).fetchone()
        if state_at_cutoff is not None:
            case_row["state"] = state_at_cutoff["state"]
        if case_row.get("closed_at") and case_row["closed_at"] > as_of:
            case_row["closed_at"] = None
        print("CASE " + dumps(case_row))

        events = conn.execute(
            """
            SELECT * FROM case_events
            WHERE case_id = %s AND knowledge_time <= %s
            ORDER BY seq
            """,
            (case_id, as_of),
        ).fetchall()
        for event in events:
            print("CASE_EVENT " + dumps(dict(event)))

        calls = conn.execute(
            """
            SELECT * FROM agent_calls
            WHERE case_id = %s AND knowledge_time <= %s
            ORDER BY knowledge_time, id
            """,
            (case_id, as_of),
        ).fetchall()
        for call in calls:
            row = dict(call)
            if row.get("prompt_version") != "legacy":
                actual_prompt_hash = sha256_hex(row["prompt_text"].encode("utf-8"))
                if actual_prompt_hash != row["prompt_sha256"]:
                    missing = True
                    print("PROMPT_HASH_MISMATCH " + row["id"])
            manifest = row.get("input_manifest") or {}
            expected_input_hash = manifest.get("input_sha256")
            if expected_input_hash:
                actual_input_hash = sha256_hex(
                    json.dumps(
                        row["input_json"], sort_keys=True, separators=(",", ":")
                    ).encode("utf-8")
                )
                if actual_input_hash != expected_input_hash:
                    missing = True
                    print("INPUT_HASH_MISMATCH " + row["id"])
            print(
                "AGENT_CALL "
                + dumps(
                    {
                        "id": row["id"],
                        "agent": row["agent"],
                        "model_id": row["model_id"],
                        "prompt_sha256": row["prompt_sha256"],
                        "valid": row["valid"],
                        "event_time": row.get("event_time"),
                        "knowledge_time": row["knowledge_time"],
                        "prompt_version": row.get("prompt_version"),
                        "output_schema_version": row.get("output_schema_version"),
                        "policy_version": row.get("policy_version"),
                    }
                )
            )
            refs = collect_document_ids(row.get("input_json")) | collect_document_ids(
                row.get("output_json")
            )
            for document_id in sorted(refs):
                doc = conn.execute(
                    """
                    SELECT id, content_sha256
                    FROM documents
                    WHERE id = %s AND knowledge_time <= %s
                    """,
                    (document_id, call["knowledge_time"]),
                ).fetchone()
                if doc is None:
                    missing = True
                    print("MISSING_DOCUMENT " + document_id)
                else:
                    print("DOCUMENT_VISIBLE " + dumps(dict(doc)))
            for document in manifest.get("documents", []):
                doc = conn.execute(
                    """
                    SELECT id, content_sha256
                    FROM documents
                    WHERE id = %s AND knowledge_time <= %s
                    """,
                    (document["id"], row["event_time"]),
                ).fetchone()
                if doc is None or doc["content_sha256"] != document["content_sha256"]:
                    missing = True
                    print("MANIFEST_DOCUMENT_MISMATCH " + document["id"])

        forecasts = conn.execute(
            """
            SELECT f.*
            FROM forecasts f
            JOIN forecast_contracts fc ON fc.id = f.contract_id
            WHERE fc.case_id = %s
              AND fc.knowledge_time <= %s
              AND f.knowledge_time <= %s
            ORDER BY f.knowledge_time, f.id
            """,
            (case_id, as_of, as_of),
        ).fetchall()
        for forecast in forecasts:
            print("FORECAST " + dumps(dict(forecast)))
            for document_id in forecast["evidence_document_ids"]:
                doc = conn.execute(
                    """
                    SELECT id, content_sha256
                    FROM documents
                    WHERE id = %s AND knowledge_time <= %s
                    """,
                    (document_id, forecast["knowledge_time"]),
                ).fetchone()
                if doc is None:
                    missing = True
                    print("MISSING_DOCUMENT " + document_id)
                else:
                    print("DOCUMENT_VISIBLE " + dumps(dict(doc)))

    return 1 if missing else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True, dest="case_id")
    parser.add_argument("--as-of", dest="as_of")
    args = parser.parse_args(argv)
    return replay(args.case_id, parse_as_of(args.as_of))


if __name__ == "__main__":
    sys.exit(main())
