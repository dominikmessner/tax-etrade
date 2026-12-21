import asyncio
import json
import re
import secrets
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictInt
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..models import InputDataError
from ..workflow import NoYearData, RateResolutionError
from .preview import Manifest, build_preview, inspect_inputs, same_figures

SESSION_SECONDS = 60 * 60
IDLE_SECONDS = 20 * 60
DEMO_YEAR = 2021
Source = Literal["demo", "existing"]
AVAILABLE = {
    "scanning": (),
    "import": ("preview", "discard"),
    "working": (),
    "failed": ("retry", "discard"),
    "review": ("confirm", "back_to_import", "discard"),
    "results": ("review", "discard"),
}


class Bootstrap(BaseModel):
    token: str


class RunStart(BaseModel):
    source: Source
    year: StrictInt | None = None


class Action(BaseModel):
    action: Literal["preview", "retry", "confirm", "review", "back_to_import", "discard"]


@dataclass
class Run:
    source: Source
    year: int
    id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    status: str = "import"
    manifest: Manifest = Manifest((), ())
    failed_stage: str = ""
    error: dict[str, str] | None = None
    report: dict[str, object] | None = None

    def has_pending_rates(self) -> bool:
        return self.report is not None and self.report.get("fx_pending") is True

    def actions(self) -> tuple[str, ...]:
        if self.status == "import" and self.report is not None:
            return ("review", "discard")
        return AVAILABLE[self.status]

    def snapshot(self) -> dict[str, object]:
        return {
            "id": self.id,
            "source": self.source,
            "year": self.year,
            "status": self.status,
            "actions": self.actions(),
            "recognized": [p.as_posix() for p in self.manifest.recognized],
            "ignored": [
                {"file": p.as_posix(), "reason": reason} for p, reason in self.manifest.ignored
            ],
            "error": self.error,
        }


def error(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def failure(exc: Exception) -> dict[str, str]:
    if isinstance(exc, NoYearData):
        years = ", ".join(map(str, exc.available_years))
        alternatives = f" Available years: {years}." if years else ""
        return error("empty_year", "Choose a year with data or import more records." + alternatives)
    if isinstance(exc, RateResolutionError):
        date_match = re.search(r"\b\d{4}-\d{2}-\d{2}\b", str(exc))
        day = f" for {date_match[0]}" if date_match else ""
        return error("unavailable_rate", f"An exchange rate{day} is unavailable. Retry resolution.")
    message = str(exc)
    if isinstance(exc, InputDataError) and message.startswith("Mixed securities:"):
        return error("mixed_symbols", "Separate the securities and start again.")
    if isinstance(exc, InputDataError) and message.startswith("Unreadable options confirmation: "):
        return error("unreadable_options", message + ". Replace or remove this file and retry.")
    if isinstance(exc, ValueError) and message.startswith("Cannot sell "):
        sale = re.search(r"\b\d{4}-\d{2}-\d{2}\b", message)
        day = f" on {sale[0]}" if sale else ""
        return error(
            "missing_history", f"A sale{day} exceeds recorded holdings. Add missing history."
        )
    return error(
        "preview_failed",
        "Check that your broker files are readable and Chromium is installed, then retry.",
    )


class LocalAccess:
    def __init__(self, app: ASGIApp, host: str, auth: "LocalSession", cookie: str) -> None:
        self.app = app
        self.host = host
        self.auth = auth
        self.cookie = cookie

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        origin = request.headers.getlist("origin")
        if (
            request.headers.getlist("host") != [self.host]
            or (origin and origin != [f"http://{self.host}"])
            or (request.method not in {"GET", "HEAD"} and not origin)
        ):
            response = JSONResponse(
                error("invalid_origin", "Open the app from its local launcher."), 403
            )
            await response(scope, receive, send)
            return
        if request.url.path.startswith("/api/") and request.url.path != "/api/bootstrap":
            if not self.auth.authorized(request.cookies.get(self.cookie, "")):
                response = JSONResponse(
                    error("unauthorized", "Open the wizard from its launcher."), 401
                )
                response.headers["Cache-Control"] = "no-store"
                await response(scope, receive, send)
                return
            if not request.url.path.endswith("/events"):
                self.auth.last_used = time.monotonic()

        async def secure_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (
                        b"content-security-policy",
                        b"default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
                    ),
                ]
                message = {**message, "headers": list(message.get("headers", [])) + headers}
            await send(message)

        await self.app(scope, receive, secure_send)


@dataclass
class LocalSession:
    token: str | None
    session: str = ""
    expires: float = 0
    last_used: float = field(default_factory=time.monotonic)

    def authorized(self, value: str) -> bool:
        return (
            bool(self.session)
            and value.isascii()
            and secrets.compare_digest(self.session, value)
            and time.monotonic() < self.expires
        )


def create_app(
    *,
    host: str,
    token: str,
    input_dir: Path,
    frontend: Path,
    quit_server: Callable[[], None] = lambda: None,
) -> FastAPI:
    cookie = f"tax_ui_session_{host.rpartition(':')[2]}"
    session = LocalSession(token)
    run: Run | None = None
    job: asyncio.Task[None] | None = None
    quitting = False

    def busy() -> bool:
        return job is not None and not job.done()

    def quit_app() -> None:
        nonlocal quitting
        quitting = True
        session.session = ""
        quit_server()

    async def idle_watch() -> None:
        while not quitting:
            await asyncio.sleep(5)
            if not busy() and time.monotonic() - session.last_used >= IDLE_SECONDS:
                quit_app()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        monitor = asyncio.create_task(idle_watch())
        try:
            yield
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
            if job is not None:
                await job

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LocalAccess, host=host, auth=session, cookie=cookie)
    if (frontend / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse(error("invalid_request", "Check the selected year or action."), 422)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(exc.detail, exc.status_code)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(frontend / "index.html")

    @app.post("/api/bootstrap")
    async def bootstrap(data: Bootstrap) -> Response:
        if not (
            session.token
            and data.token.isascii()
            and secrets.compare_digest(session.token, data.token)
        ):
            raise HTTPException(401, error("invalid_token", "Open the wizard from its launcher."))
        session.token = None
        session.session = secrets.token_urlsafe(32)
        session.last_used = time.monotonic()
        session.expires = session.last_used + SESSION_SECONDS
        response = Response(status_code=204)
        response.set_cookie(
            cookie,
            session.session,
            httponly=True,
            samesite="strict",
            max_age=SESSION_SECONDS,
            path="/api",
        )
        return response

    @app.get("/api/wizard")
    async def wizard() -> dict[str, object]:
        if run is not None and run.status in {"review", "results"} and run.has_pending_rates():
            start_work(run, "reopen_rates" if run.status == "results" else "preview_rates")
        current_year = date.today().year
        return {
            "demo_year": DEMO_YEAR,
            "default_year": current_year - 1,
            "current_year": current_year,
            "run": run.snapshot() if run is not None else None,
        }

    async def work(current: Run, stage: str) -> None:
        try:
            if stage == "scan":
                current.manifest = await asyncio.to_thread(inspect_inputs, input_dir)
                current.status = "import"
            else:
                if stage == "preview_retry" and current.source == "existing":
                    current.manifest = await asyncio.to_thread(inspect_inputs, input_dir)
                updated = await asyncio.to_thread(
                    build_preview,
                    current.year,
                    current.source == "demo",
                    input_dir,
                    current.manifest,
                )
                unchanged = stage == "reopen_rates" and same_figures(current.report, updated)
                current.report = updated
                current.status = "results" if unchanged else "review"
        except Exception as exc:
            current.failed_stage = stage
            current.error = failure(exc)
            current.status = "failed"
        finally:
            session.last_used = time.monotonic()

    def start_work(current: Run, stage: str) -> None:
        nonlocal job
        current.status = "scanning" if stage == "scan" else "working"
        current.error = None
        job = asyncio.create_task(work(current, stage))

    @app.post("/api/runs", status_code=201)
    async def create_run(data: RunStart) -> dict[str, object]:
        nonlocal run
        if run is not None or quitting:
            raise HTTPException(
                409, error("run_exists", "Finish or discard the current run first.")
            )
        year = data.year
        current_year = date.today().year
        if year is None:
            year = DEMO_YEAR if data.source == "demo" else current_year - 1
        if not 1 <= year <= current_year or (
            data.source == "demo" and year not in (2020, 2021, 2022)
        ):
            raise HTTPException(
                422,
                error(
                    "invalid_year", "Choose a supported tax year. Future years are not available."
                ),
            )
        run = Run(data.source, year)
        if data.source == "existing":
            start_work(run, "scan")
        return run.snapshot()

    def find_run(run_id: str) -> Run:
        if run is None or run.id != run_id:
            raise HTTPException(404, error("run_not_found", "Start a new run."))
        return run

    @app.get("/api/runs/{run_id}")
    async def snapshot(run_id: str) -> dict[str, object]:
        return find_run(run_id).snapshot()

    @app.post("/api/runs/{run_id}/actions")
    async def action(run_id: str, data: Action) -> dict[str, object] | None:
        nonlocal run
        current = find_run(run_id)
        if data.action not in current.actions():
            raise HTTPException(409, error("invalid_action", "That action is not available yet."))
        if data.action == "discard":
            run = None
            return None
        if data.action in {"preview", "retry"}:
            stage = "preview" if data.action == "preview" else current.failed_stage
            if stage == "preview" and data.action == "retry":
                stage = "preview_retry"
            start_work(current, stage)
        elif data.action == "confirm":
            current.status = "results"
        elif data.action == "back_to_import":
            current.status = "import"
        elif current.has_pending_rates():
            start_work(current, "preview_rates")
        else:
            current.status = "review"
        return current.snapshot()

    @app.get("/api/runs/{run_id}/events")
    async def events(run_id: str, request: Request) -> StreamingResponse:
        current = find_run(run_id)

        async def stream() -> AsyncIterator[str]:
            last = ""
            count = 0
            while (
                run is current
                and not quitting
                and not await request.is_disconnected()
                and session.authorized(request.cookies.get(cookie, ""))
            ):
                payload = json.dumps(current.snapshot())
                if payload != last:
                    yield f"data: {payload}\n\n"
                    last = payload
                elif count % 40 == 0:
                    yield ": heartbeat\n\n"
                count += 1
                await asyncio.sleep(0.25)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/runs/{run_id}/report")
    async def report(run_id: str) -> dict[str, object]:
        current = find_run(run_id)
        if current.report is None:
            raise HTTPException(409, error("report_not_ready", "Calculate a preview first."))
        return current.report

    @app.post("/api/quit", status_code=204)
    async def quit_wizard() -> Response:
        if busy():
            raise HTTPException(409, error("run_busy", "Wait for the active work to finish."))
        quit_app()
        return Response(status_code=204, headers={"Set-Cookie": f"{cookie}=; Max-Age=0; Path=/api"})

    return app
