from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
from typing import Any

import trafilatura
from lxml import html
from pypdf import PdfReader

from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.ledger.hashing import sha256_hex
from desk.pipeline.queue import enqueue

PARSER_VERSION = "v1:trafilatura+lxml-fallback+pypdf"


def utcnow() -> datetime:
    return datetime.now(UTC)


def store_document(
    *,
    source_type: str,
    source_url: str,
    raw: bytes,
    publisher_time: datetime | None,
    entity_id: str | None,
    meta: dict[str, Any],
) -> str:
    digest = sha256_hex(raw)
    retrieved_time = utcnow()
    event_time = publisher_time or retrieved_time
    event_time_inferred = publisher_time is None

    with connection() as conn, conn.transaction():
        document_id = new_id()
        # ON CONFLICT DO NOTHING makes concurrent ingestion of identical
        # content race-free: exactly one insert wins; losers re-select.
        inserted = conn.execute(
            """
                INSERT INTO documents (
                  id, entity_id, source_type, source_url, publisher_time,
                  retrieved_time, event_time, event_time_inferred,
                  content_sha256, raw_bytes, meta
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (content_sha256) DO NOTHING
                RETURNING id
                """,
            (
                document_id,
                entity_id,
                source_type,
                source_url,
                publisher_time,
                retrieved_time,
                event_time,
                event_time_inferred,
                digest,
                raw,
                jsonb(meta),
            ),
        ).fetchone()
        if inserted is None:
            existing = conn.execute(
                "SELECT id FROM documents WHERE content_sha256 = %s",
                (digest,),
            ).fetchone()
            return existing["id"]

        enqueue("parse_document", {"document_id": document_id}, conn=conn)
        return document_id


def parse_document(document_id: str) -> None:
    with connection() as conn:
        row = conn.execute(
            """
            SELECT id, source_url, source_type, raw_bytes, meta, parsed_text, parser_version
            FROM documents
            WHERE id = %s
            """,
            (document_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"document not found: {document_id}")
        if row["parsed_text"] is not None or row["parser_version"] is not None:
            return

        parsed_text = extract_text(
            raw=bytes(row["raw_bytes"]),
            source_url=row["source_url"],
            source_type=row["source_type"],
            meta=row["meta"],
        )
        with conn.transaction():
            conn.execute(
                """
                UPDATE documents
                SET parsed_text = %s, parser_version = %s
                WHERE id = %s AND parsed_text IS NULL AND parser_version IS NULL
                """,
                (parsed_text, PARSER_VERSION, document_id),
            )


def extract_text(*, raw: bytes, source_url: str, source_type: str, meta: dict[str, Any]) -> str:
    content_type = str(meta.get("content_type", "")).lower()
    lower_url = source_url.lower()
    if "pdf" in content_type or lower_url.endswith(".pdf"):
        return extract_pdf(raw)

    decoded = raw.decode("utf-8", errors="replace")
    looks_like_html = (
        "html" in content_type
        or "<html" in decoded[:1000].lower()
        or lower_url.endswith((".htm", ".html"))
    )
    if looks_like_html:
        extracted = trafilatura.extract(decoded)
        return extracted if extracted else extract_html_fallback(decoded)

    return decoded


def extract_html_fallback(decoded: str) -> str:
    """Recover visible text when trafilatura rejects filing-style HTML."""
    try:
        root = html.fromstring(decoded)
    except (ValueError, html.etree.ParserError):
        return decoded
    for node in root.xpath("//script|//style|//noscript"):
        node.drop_tree()
    return "\n".join(line.strip() for line in root.text_content().splitlines() if line.strip())


def document_text_for_agents(
    *,
    raw: bytes,
    parsed_text: str | None,
    source_url: str,
    source_type: str,
    meta: dict[str, Any],
) -> str:
    """Return clean evidence, repairing legacy rows whose parser stored raw HTML.

    Agent calls persist the resulting EVIDENCE in agent_calls.input_json, so
    this deterministic read-time repair preserves the immutable document row
    while making old filings usable immediately.
    """
    parsed = parsed_text or ""
    looks_unparsed = "<html" in parsed[:2000].lower() or parsed.count("<") > 100
    if parsed and not looks_unparsed:
        return parsed
    return extract_text(
        raw=raw,
        source_url=source_url,
        source_type=source_type,
        meta=meta,
    )


def extract_pdf(raw: bytes) -> str:
    reader = PdfReader(BytesIO(raw))
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n\n".join(pages).strip()
