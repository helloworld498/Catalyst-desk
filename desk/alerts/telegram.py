"""Telegram push alerts for case activity.

Deterministic notifier: tails case_events for state changes worth a push
(case opened, case awaiting human review), sends one Telegram message per
event, and records the send in alerts_sent so reruns never double-notify.
Decoupled from the pipeline by design — replay and handlers never touch it.
"""

from __future__ import annotations

import logging

import httpx

from config.settings import get_settings
from desk.db.pool import connection
from desk.ids import new_id

LOG = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
CHANNEL = "telegram"

# States whose *entry* triggers a push. Dislocations attached to existing
# cases use their own event type because the case state remains monotonic.
ALERT_STATES = ("TRIGGERED", "IN_REVIEW")

# On a fresh alerts_sent table only look back this far, so the first run
# doesn't replay the whole case history to the chat.
LOOKBACK_HOURS = 24


def pending_alerts(conn) -> list[dict]:
    return conn.execute(
        """
        SELECT ce.id AS event_id,
               ce.case_id,
               CASE
                 WHEN ce.event_type = 'dislocation_detected' THEN 'DISLOCATION'
                 ELSE ce.payload->>'to'
               END AS to_state,
               ce.knowledge_time,
               ce.payload AS event_payload,
               c.category,
               e.primary_ticker,
               e.name AS entity_name
        FROM case_events ce
        JOIN cases c ON c.id = ce.case_id
        LEFT JOIN entities e ON e.id = c.entity_id
        WHERE (
            (ce.event_type = 'state_change' AND ce.payload->>'to' = ANY(%s))
            OR ce.event_type = 'dislocation_detected'
          )
          AND ce.knowledge_time >= now() - make_interval(hours => %s)
          AND NOT EXISTS (
            SELECT 1 FROM alerts_sent s WHERE s.case_event_id = ce.id
          )
        ORDER BY ce.knowledge_time
        """,
        (list(ALERT_STATES), LOOKBACK_HOURS),
    ).fetchall()


def review_summary(conn, case_id: str) -> list[dict]:
    """Open contracts + latest forecast probability, for IN_REVIEW messages."""
    return conn.execute(
        """
        SELECT fc.question,
               fc.deadline,
               f.probability,
               f.abstained
        FROM forecast_contracts fc
        LEFT JOIN LATERAL (
          SELECT probability, abstained
          FROM forecasts
          WHERE contract_id = fc.id
          ORDER BY knowledge_time DESC
          LIMIT 1
        ) f ON true
        WHERE fc.case_id = %s AND fc.status = 'open'
        ORDER BY fc.deadline
        """,
        (case_id,),
    ).fetchall()


def pending_operational_alerts(conn) -> list[dict]:
    return conn.execute(
        """
        SELECT alert.*
        FROM operational_alerts alert
        WHERE NOT EXISTS (
          SELECT 1 FROM operational_alert_deliveries delivery
          WHERE delivery.alert_id = alert.id AND delivery.channel = %s
        )
        ORDER BY alert.event_time, alert.id
        """,
        (CHANNEL,),
    ).fetchall()


def format_message(alert: dict, contracts: list[dict]) -> str:
    ticker = alert["primary_ticker"] or "?"
    header = {
        "TRIGGERED": f"\N{HIGH VOLTAGE SIGN} Case opened: {ticker} ({alert['category']})",
        "IN_REVIEW": f"\N{WHITE HEAVY CHECK MARK} Review needed: {ticker} ({alert['category']})",
        "DISLOCATION": f"\N{CHART WITH DOWNWARDS TREND} Price dislocation: {ticker}",
    }[alert["to_state"]]
    lines = [header, alert["case_id"]]
    if alert["entity_name"]:
        lines.append(alert["entity_name"])
    if alert["to_state"] == "DISLOCATION":
        payload = alert["event_payload"] or {}
        move = payload.get("daily_return")
        sigma = payload.get("sigma_move")
        volume = payload.get("volume_ratio_20d")
        details: list[str] = []
        if move is not None:
            details.append(f"move {float(move):+.1%}")
        if sigma is not None:
            details.append(f"{float(sigma):.1f} sigma")
        if volume is not None:
            details.append(f"volume {float(volume):.1f}x")
        if details:
            lines.append(" · ".join(details))
        lines.append("New evidence attached; research update queued when applicable.")
    for c in contracts:
        if c["abstained"]:
            p = "abstained"
        elif c["probability"] is not None:
            p = f"p={float(c['probability']):.2f}"
        else:
            p = "no forecast"
        deadline = c["deadline"].strftime("%Y-%m-%d %H:%MZ")
        lines.append(f"\N{BULLET} {c['question']} — {p}, deadline {deadline}")
    return "\n".join(lines)


def format_operational_message(alert: dict) -> str:
    if alert["status"] == "recovered":
        return "Operational health recovered\n" + alert["message"]
    severity = str(alert["severity"]).upper()
    lines = [f"Operational health {severity}", alert["message"]]
    checks = (alert["payload"] or {}).get("checks", {})
    for check_id in sorted(checks):
        check = checks[check_id]
        lines.append(f"{check_id}: {check.get('message', 'degraded')}")
    return "\n".join(lines)


def send_telegram(client: httpx.Client, token: str, chat_id: str, text: str) -> None:
    # Never build the URL into log/error strings — it carries the bot token.
    response = client.post(
        f"{API_BASE}/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text},
    )
    if response.is_error:
        raise RuntimeError(f"telegram sendMessage failed: HTTP {response.status_code}")


def run_once(send=None) -> int:
    """Send pending alerts; returns the number sent. `send` is injectable
    for tests (called with the formatted message text)."""
    settings = get_settings()
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        LOG.info("telegram alerts disabled (token or chat id unset)")
        return 0

    sent = 0
    with connection() as conn:
        alerts = pending_alerts(conn)
        operational_alerts = pending_operational_alerts(conn)
        if not alerts and not operational_alerts:
            return 0
        with httpx.Client(timeout=15.0) as client:
            for alert in alerts:
                contracts = (
                    review_summary(conn, alert["case_id"])
                    if alert["to_state"] == "IN_REVIEW"
                    else []
                )
                text = format_message(alert, contracts)
                if send is not None:
                    send(text)
                else:
                    send_telegram(
                        client,
                        settings.telegram_bot_token,
                        settings.telegram_chat_id,
                        text,
                    )
                conn.execute(
                    "INSERT INTO alerts_sent (case_event_id, channel) VALUES (%s, %s)",
                    (alert["event_id"], CHANNEL),
                )
                # Commit per alert (not a savepoint): a failed send later in
                # the batch must not roll back dedupe rows for messages
                # already delivered.
                conn.commit()
                sent += 1
                LOG.info(
                    "alert sent case_id=%s state=%s", alert["case_id"], alert["to_state"]
                )
            for alert in operational_alerts:
                text = format_operational_message(alert)
                if send is not None:
                    send(text)
                else:
                    send_telegram(
                        client,
                        settings.telegram_bot_token,
                        settings.telegram_chat_id,
                        text,
                    )
                conn.execute(
                    """
                    INSERT INTO operational_alert_deliveries (
                      id, alert_id, channel, event_time
                    ) VALUES (%s, %s, %s, now())
                    """,
                    (new_id(), alert["id"], CHANNEL),
                )
                conn.commit()
                sent += 1
                LOG.info(
                    "operational alert sent alert_id=%s status=%s",
                    alert["id"],
                    alert["status"],
                )
    return sent


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    run_once()


if __name__ == "__main__":
    main()
