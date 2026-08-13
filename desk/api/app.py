import hmac
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from config.settings import get_settings
from desk.api.cases import router as cases_router
from desk.api.dislocations import router as dislocations_router
from desk.api.events import router as events_router
from desk.api.health import router as health_router
from desk.api.metrics import router as metrics_router
from desk.api.status import router as status_router

# /dash serves a static HTML shell with no data in it; every data call the
# page makes goes through the authenticated JSON endpoints.
AUTH_EXEMPT_PATHS = {"/healthz", "/livez", "/dash"}
DASH_PATH = Path(__file__).resolve().parents[2] / "dash" / "index.html"


def create_app() -> FastAPI:
    app = FastAPI(title="Catalyst Desk", version="0.1.0")

    @app.middleware("http")
    async def bearer_auth(request: Request, call_next):
        if request.url.path in AUTH_EXEMPT_PATHS:
            return await call_next(request)
        token = get_settings().api_bearer_token
        if not token:
            return JSONResponse(
                status_code=503,
                content={"detail": "API_BEARER_TOKEN is not configured"},
            )
        provided = request.headers.get("authorization", "")
        if not hmac.compare_digest(provided, f"Bearer {token}"):
            return JSONResponse(status_code=401, content={"detail": "unauthorized"})
        return await call_next(request)

    @app.get("/dash", include_in_schema=False)
    def dash() -> FileResponse:
        return FileResponse(DASH_PATH, media_type="text/html")

    app.include_router(health_router)
    app.include_router(events_router)
    app.include_router(cases_router)
    app.include_router(dislocations_router)
    app.include_router(status_router)
    app.include_router(metrics_router)
    return app


app = create_app()
