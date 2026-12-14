from contextlib import asynccontextmanager
import csv
import io
import os
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
import duckdb

from incident import Conflict, Service
import ledger
import retrieval

WEB = Path(__file__).parent / "web"


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Sample(Request):
    day: str
    count: int = Field(ge=10, le=1000)
    live: bool = False

    @field_validator("day")
    @classmethod
    def known(cls, value):
        if value not in ledger.DATES:
            raise ValueError("Choose a published date")
        return value


class Decision(Request):
    revision: str = Field(min_length=1, max_length=64)
    action: str = Field(min_length=1, max_length=16)


class Question(Request):
    question: str = Field(min_length=4, max_length=240)
    live: bool = False


def create(path):
    service = Service(path)

    @asynccontextmanager
    async def lifespan(app):
        yield
        service.close()

    app = FastAPI(title="Pipeline Rescue", lifespan=lifespan)
    app.mount("/assets", StaticFiles(directory=WEB), name="assets")

    @app.exception_handler(Conflict)
    async def conflict(_, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(ValueError)
    @app.exception_handler(duckdb.Error)
    async def validation(_, exc):
        return JSONResponse(
            {"detail": "Data integrity or query check failed. No report released."}, 422
        )

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/api/config")
    def settings():
        return {
            "live": bool(os.getenv("GROQ_API_KEY")),
            "dates": ledger.DATES,
            "model": retrieval.MODEL,
        }

    @app.post("/api/preview")
    def preview(sample: Sample):
        return ledger.detect(sample.day, sample.count)

    @app.post("/api/incidents")
    def start(sample: Sample):
        return service.start(**sample.model_dump())

    @app.get("/api/incidents/{key}")
    def view(key: UUID, response: Response):
        response.headers["Cache-Control"] = "no-store"
        try:
            return service.get(key.hex)
        except KeyError:
            raise HTTPException(404, "Unknown incident") from None

    @app.post("/api/incidents/{key}/decisions")
    def decide(key: UUID, decision: Decision):
        try:
            return service.advance(key.hex, **decision.model_dump())
        except KeyError:
            raise HTTPException(404, "Unknown incident") from None

    @app.get("/api/incidents/{key}/report.csv")
    def download(key: UUID):
        try:
            rows = service.report(key.hex)
        except KeyError:
            raise HTTPException(404, "Unknown incident") from None
        body = io.StringIO()
        writer = csv.writer(body)
        writer.writerow(
            ["source_row", "nys_congestion_cents", "mta_zone_cents", "combined_cents"]
        )
        writer.writerows((i, x, y, x + y) for i, x, y in rows)
        return Response(
            body.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="charges-{key.hex[:8]}.csv"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/ask")
    def ask(data: Question):
        return retrieval.answer(
            data.question, retrieval.lookup(data.question), data.live
        )

    return app


def factory():
    return create(os.getenv("RESCUE_DB", "incidents.db"))
