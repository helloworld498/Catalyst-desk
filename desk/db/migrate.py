from __future__ import annotations

import hashlib
from pathlib import Path

import psycopg

from config.settings import get_settings

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = ROOT / "db" / "migrations"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def ensure_schema_migrations(conn: psycopg.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
          filename text PRIMARY KEY,
          sha256 text NOT NULL,
          applied_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def applied_migrations(conn: psycopg.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT filename, sha256 FROM schema_migrations").fetchall()
    return {row[0]: row[1] for row in rows}


def verify_applied_files(applied: dict[str, str], files: dict[str, Path]) -> None:
    for filename, recorded_hash in applied.items():
        path = files.get(filename)
        if path is None:
            raise RuntimeError(f"Applied migration missing from disk: {filename}")
        actual_hash = sha256_hex(path.read_bytes())
        if actual_hash != recorded_hash:
            raise RuntimeError(f"Applied migration hash changed: {filename}")


def apply_migrations() -> list[str]:
    settings = get_settings()
    files = {path.name: path for path in migration_files()}
    applied_now: list[str] = []

    with psycopg.connect(settings.database_url) as conn:
        with conn.transaction():
            ensure_schema_migrations(conn)
        applied = applied_migrations(conn)
        verify_applied_files(applied, files)

        for filename in sorted(files):
            if filename in applied:
                continue
            path = files[filename]
            body = path.read_text(encoding="utf-8")
            digest = sha256_hex(path.read_bytes())
            with conn.transaction():
                conn.execute(body)
                conn.execute(
                    "INSERT INTO schema_migrations (filename, sha256) VALUES (%s, %s)",
                    (filename, digest),
                )
            applied_now.append(filename)

    return applied_now


def main() -> None:
    for filename in apply_migrations():
        print(f"applied {filename}")


if __name__ == "__main__":
    main()
