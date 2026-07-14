from __future__ import annotations

from desk.ledger import documents

FILING_HTML = b"""
<html>
  <head><style>.hidden { display: none; }</style><script>ignore()</script></head>
  <body>
    <div>FORM 6-K</div>
    <table>
      <tr><th>Month</th><th>Net Revenue</th></tr>
      <tr><td>June 2026</td><td>NT$ 263.7 billion</td></tr>
    </table>
  </body>
</html>
"""


def test_html_fallback_recovers_filing_table(monkeypatch):
    monkeypatch.setattr(documents.trafilatura, "extract", lambda _decoded: None)

    text = documents.extract_text(
        raw=FILING_HTML,
        source_url="https://www.sec.gov/filing.htm",
        source_type="edgar_filing",
        meta={},
    )

    assert "June 2026" in text
    assert "Net Revenue" in text
    assert "ignore()" not in text
    assert "<table>" not in text


def test_agent_text_repairs_legacy_raw_html(monkeypatch):
    monkeypatch.setattr(documents.trafilatura, "extract", lambda _decoded: None)
    raw_html = FILING_HTML.decode()

    text = documents.document_text_for_agents(
        raw=FILING_HTML,
        parsed_text=raw_html,
        source_url="https://www.sec.gov/filing.htm",
        source_type="edgar_filing",
        meta={},
    )

    assert "June 2026" in text
    assert len(text) < len(raw_html)
