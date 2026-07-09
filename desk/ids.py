from uuid import uuid4

try:
    from ulid import ULID
except ImportError:  # pragma: no cover - development fallback before uv sync
    ULID = None


def new_id() -> str:
    if ULID is None:
        return uuid4().hex
    return str(ULID())
