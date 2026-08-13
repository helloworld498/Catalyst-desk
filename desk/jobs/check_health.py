import logging

from desk.operations.health import evaluate_health


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    report = evaluate_health()
    print(
        {
            "health_report_id": report.id,
            "status": report.status,
            "fingerprint": report.fingerprint,
        }
    )


if __name__ == "__main__":
    main()
