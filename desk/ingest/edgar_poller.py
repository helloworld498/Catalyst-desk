from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from config.settings import get_settings
from desk.db.pool import connection
from desk.ingest._ratelimit import edgar_bucket
from desk.ledger.documents import store_document
from desk.operations.runs import run_source

LOG = logging.getLogger(__name__)
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession_no_dashless}/{filename}"
FORM_TYPES = {"8-K", "10-Q", "10-K", "6-K"}


def utcnow() -> datetime:
    return datetime.now(UTC)


def poll_edgar() -> None:
    settings = get_settings()
    if "@" not in settings.edgar_user_agent:
        raise RuntimeError("EDGAR_USER_AGENT must include contact email")
    headers = {"User-Agent": settings.edgar_user_agent}

    with httpx.Client(timeout=60, headers=headers) as client, connection() as conn:
        universe = load_universe_ciks(conn, utcnow())
        for entity_id, cik in universe:
            try:
                poll_entity(client, conn, entity_id, cik)
            except Exception:
                LOG.exception("edgar poll failed cik=%s", cik)


def load_universe_ciks(conn, as_of: datetime) -> list[tuple[str, str]]:
    rows = conn.execute(
        """
        SELECT entity_id, value AS cik
        FROM entity_aliases
        WHERE namespace = 'cik'
          AND valid_from <= %s
          AND (valid_to IS NULL OR valid_to > %s)
          AND knowledge_time <= %s
        ORDER BY value
        """,
        (as_of, as_of, as_of),
    ).fetchall()
    return [(row["entity_id"], row["cik"]) for row in rows]


# Only filings this recent are ingested. Without this, the first poll pulls
# SEC's full "recent" list (up to ~1000 filings/company, years back), opening
# cases on long-resolved catalysts the models may know the outcomes of.
LOOKBACK_DAYS = 7


def poll_entity(client: httpx.Client, conn, entity_id: str, cik: str) -> None:
    payload = edgar_get(client, SUBMISSIONS_URL.format(cik=cik))
    recent = payload.get("filings", {}).get("recent", {})
    filings = zip_recent_filings(recent)
    cutoff = (utcnow() - timedelta(days=LOOKBACK_DAYS)).date().isoformat()
    for filing in filings:
        if filing.get("form") not in FORM_TYPES:
            continue
        if str(filing.get("filingDate", "")) < cutoff:
            continue
        accession_no = filing["accessionNumber"]
        primary = filing["primaryDocument"]
        # The primary document is stored LAST, so it doubles as the
        # completion marker: a crash mid-accession leaves the primary
        # missing and the whole accession is retried next poll (already
        # stored exhibits are skipped per-component below). This fixes the
        # bug where a partial download permanently suppressed exhibits.
        if component_stored(conn, accession_no, primary):
            continue
        publisher_time = parse_acceptance_time(filing.get("acceptanceDateTime"))
        filenames = primary_and_exhibits(client, cik, accession_no, filing)
        ordered = [name for name in filenames if name != primary] + [primary]
        for filename in ordered:
            if component_stored(conn, accession_no, filename):
                continue
            url = archive_url(cik, accession_no, filename)
            raw = edgar_get_bytes(client, url)
            # store_document enqueues parse_document; the parse handler
            # chains triage once parsed_text exists (orchestrator).
            store_document(
                source_type="edgar_filing",
                source_url=url,
                raw=raw,
                publisher_time=publisher_time,
                entity_id=entity_id,
                meta={
                    "accession_no": accession_no,
                    "form_type": filing.get("form"),
                    "primary_document": primary,
                    "filename": filename,
                },
            )


def zip_recent_filings(recent: dict[str, list[Any]]) -> list[dict[str, Any]]:
    if not recent:
        return []
    keys = list(recent)
    rows = []
    for values in zip(*(recent[key] for key in keys), strict=False):
        rows.append(dict(zip(keys, values, strict=False)))
    return rows


def component_stored(conn, accession_no: str, filename: str) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM documents
        WHERE meta->>'accession_no' = %s AND meta->>'filename' = %s
        LIMIT 1
        """,
        (accession_no, filename),
    ).fetchone()
    return row is not None


def primary_and_exhibits(
    client: httpx.Client,
    cik: str,
    accession_no: str,
    filing: dict[str, Any],
) -> list[str]:
    filenames = [filing["primaryDocument"]]
    accession_no_dashless = accession_no.replace("-", "")
    index_url = (
        f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession_no_dashless}/index.json"
    )
    try:
        index = edgar_get(client, index_url)
    except httpx.HTTPError:
        return filenames
    for item in index.get("directory", {}).get("item", []):
        name = item.get("name", "")
        if name.upper().startswith("EX-99"):
            filenames.append(name)
    return list(dict.fromkeys(filenames))


def parse_acceptance_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def archive_url(cik: str, accession_no: str, filename: str) -> str:
    return ARCHIVE_URL.format(
        cik_int=int(cik),
        accession_no_dashless=accession_no.replace("-", ""),
        filename=filename,
    )


def edgar_get(client: httpx.Client, url: str) -> dict:
    edgar_bucket.wait()
    response = client.get(url)
    response.raise_for_status()
    return response.json()


def edgar_get_bytes(client: httpx.Client, url: str) -> bytes:
    edgar_bucket.wait()
    response = client.get(url)
    response.raise_for_status()
    return response.content


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    run_source("edgar", poll_edgar)


if __name__ == "__main__":
    main()
