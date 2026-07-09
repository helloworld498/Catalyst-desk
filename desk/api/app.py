from fastapi import FastAPI

from desk.api.cases import router as cases_router
from desk.api.events import router as events_router
from desk.api.health import router as health_router


def create_app() -> FastAPI:
    app = FastAPI(title="Catalyst Desk", version="0.1.0")
    app.include_router(health_router)
    app.include_router(events_router)
    app.include_router(cases_router)
    return app


app = create_app()
