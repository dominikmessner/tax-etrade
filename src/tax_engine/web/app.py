import asyncio
import json
import re
import secrets
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, redirect_stdout
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date
from functools import partial
from os import devnull
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from threading import Event
from typing import Literal, TypeVar
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictInt
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..integrations.etrade.common import (
    SESSION_FILE,
    DownloadCancelled,
    SessionError,
    stockplan_account,
)
from ..integrations.etrade.login import login
from ..models import InputDataError
from ..workflow import NoYearData, RateResolutionError
from .exports import Exports, prepare_exports
from .imports import STEPS, download_step, safe_filename, stage_file
from .preview import MAX_FILE_SIZE, Manifest, Preview, build_preview, inspect_inputs

SESSION_SECONDS = 60 * 60
IDLE_SECONDS = 20 * 60
DEMO_YEAR = 2021
Source = Literal["demo", "existing", "manual", "etrade"]
AVAILABLE = {
    "scanning": (),
    "import": ("preview", "discard"),
    "working": (),
    "uploading": (),
    "login": ("cancel",),
    "downloading": ("cancel",),
    "exporting": (),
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
    action: Literal[
        "preview",
        "retry",
        "confirm",
        "review",
        "back_to_import",
        "discard",
        "login",
        "use_saved",
        "cancel",
        "export",
        "retry_export",
    ]
    fetch_confirmations: bool = False


class Forget(BaseModel):
    confirm: Literal[True]


T = TypeVar("T")


def quiet_call(operation: Callable[[], T]) -> T:
    with open(devnull, "w") as quiet, redirect_stdout(quiet):
        return operation()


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
    staging: TemporaryDirectory[str] | None = None
    cancel: Event = field(default_factory=Event)
    progress: dict[str, dict[str, str | int | None]] = field(default_factory=dict)
    broker_account: str | None = None
    broker_ready: bool = False
    needs_login: bool = False
    saved_session: bool = False
    upload_count: int = 0
    uploaded_bytes: int = 0
    preview: Preview | None = None
    exports: Exports | None = None
    export_failed: bool = False
    fetch_confirmations: bool = False

    def inbox(self, fallback: Path) -> Path:
        if self.staging is not None and self.source in {"manual", "etrade"}:
            return Path(self.staging.name) / "input"
        return fallback

    def reset_broker_progress(self) -> None:
        self.progress = {step: {"state": "pending", "done": None, "total": None} for step in STEPS}
        self.manifest = Manifest((), ())
        self.report = None
        self.broker_ready = False

    def actions(self) -> tuple[str, ...]:
        if self.status == "import" and self.report is not None:
            return ("review", "discard")
        if self.status == "import" and self.source == "etrade" and not self.broker_ready:
            return ("login", "discard") if self.needs_login else ("login", "use_saved", "discard")
        if self.status == "import" and self.source == "manual" and not self.manifest.recognized:
            return ("discard",)
        if self.status == "results":
            recalculate = ("preview",) if self.report and self.report.get("fx_pending") else ()
            if self.export_failed:
                return (*recalculate, "review", "discard", "retry_export")
            if self.exports is None:
                return (*recalculate, "review", "discard", "export")
            return (*recalculate, *AVAILABLE["results"])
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
            "progress": [{"step": STEPS[k], **v} for k, v in self.progress.items()],
            "saved_session": self.saved_session,
            "export": {
                "location": str(self.exports.directory) if self.exports else None,
                "complete": self.exports.complete if self.exports else False,
                "artifacts": sorted(self.exports.artifacts) if self.exports else [],
                "warnings": self.exports.warnings if self.exports else [],
                "failed": self.export_failed,
            },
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
    output_dir: Path = Path("output"),
) -> FastAPI:
    cookie = f"tax_ui_session_{host.rpartition(':')[2]}"
    session = LocalSession(token)
    run: Run | None = None
    job: asyncio.Task[None] | None = None
    quitting = False
    session_file = input_dir / SESSION_FILE.name

    def saved_session() -> bool:
        return (
            not input_dir.is_symlink() and not session_file.is_symlink() and session_file.is_file()
        )

    def busy() -> bool:
        return (job is not None and not job.done()) or (
            run is not None and run.status == "uploading"
        )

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
            if run is not None:
                run.cancel.set()
            if job is not None:
                await job
            if run is not None and run.staging is not None:
                run.staging.cleanup()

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
        current_year = date.today().year
        return {
            "demo_year": DEMO_YEAR,
            "default_year": current_year - 1,
            "current_year": current_year,
            "run": run.snapshot() if run is not None else None,
            "saved_session": saved_session(),
        }

    async def broker_work(current: Run, stage: str) -> None:
        def checkpoint() -> None:
            if current.cancel.is_set():
                raise DownloadCancelled

        if input_dir.is_symlink() or session_file.is_symlink():
            raise SessionError("Saved-session path is not available.")
        if stage == "login":
            await asyncio.to_thread(quiet_call, lambda: login(session_file, checkpoint=checkpoint))
        elif not saved_session():
            raise SessionError("No saved session.")
        checkpoint()
        current.saved_session = saved_session()
        current.needs_login = False
        current.status = "downloading"
        inbox = current.inbox(input_dir)
        account = await asyncio.to_thread(quiet_call, partial(stockplan_account, session_file))
        checkpoint()
        if current.broker_account is not None and current.broker_account != account:
            if current.staging is not None and inbox.exists():
                await asyncio.to_thread(rmtree, inbox)
            current.reset_broker_progress()
        current.broker_account = account
        loop = asyncio.get_running_loop()
        for step, entry in current.progress.items():
            if entry["state"] in {"complete", "skipped"}:
                continue
            checkpoint()
            entry["state"] = "running"

            def update(entry: dict[str, str | int | None], done: int, total: int) -> None:
                entry.update(done=done, total=total)

            def progress(done: int, total: int, entry: dict[str, str | int | None] = entry) -> None:
                loop.call_soon_threadsafe(update, entry, done, total)
                checkpoint()

            try:
                count = await asyncio.to_thread(
                    quiet_call,
                    partial(
                        download_step, step, inbox, session_file, progress, input_dir=input_dir
                    ),
                )
            except DownloadCancelled:
                entry["state"] = "paused"
                raise
            except SessionError:
                entry["state"] = "paused"
                raise
            except Exception:
                entry["state"] = "failed"
                raise
            entry.update(state="skipped" if count is None else "complete", done=count, total=count)

        checkpoint()
        current.manifest = await asyncio.to_thread(inspect_inputs, inbox)
        current.broker_ready = True
        current.status = "import"

    async def work(current: Run, stage: str) -> None:
        try:
            if stage == "scan":
                current.manifest = await asyncio.to_thread(inspect_inputs, input_dir)
                current.status = "import"
            elif stage in {"login", "download"}:
                await broker_work(current, stage)
            elif stage == "export":
                assert current.preview is not None
                exports = current.exports
                if exports is None:
                    exports = await asyncio.to_thread(
                        Exports.create, output_dir, current.year, current.source == "demo"
                    )
                else:
                    exports = deepcopy(exports)
                fetch_session = (
                    session_file
                    if current.fetch_confirmations
                    and current.source != "demo"
                    and not input_dir.is_symlink()
                    and not session_file.is_symlink()
                    else None
                )
                await asyncio.to_thread(
                    quiet_call,
                    partial(prepare_exports, current.preview, exports, current.year, fetch_session),
                )
                current.exports = exports
                current.fetch_confirmations = False
                current.report = current.preview.as_dict()
                current.export_failed = not exports.complete
                current.status = "results"
            else:
                if stage == "preview_retry" and current.source == "existing":
                    current.manifest = await asyncio.to_thread(inspect_inputs, input_dir)
                assert current.staging is not None
                current.preview = await asyncio.to_thread(
                    build_preview,
                    current.year,
                    current.source == "demo",
                    current.inbox(input_dir),
                    current.manifest,
                    Path(current.staging.name) / "reviewed",
                )
                current.report = current.preview.as_dict()
                current.status = "review"
        except DownloadCancelled:
            current.status = "import"
            current.error = error("import_paused", "Import stopped. Completed downloads were kept.")
        except SessionError:
            current.status = "import"
            current.needs_login = True
            current.error = error(
                "sign_in_required",
                "Sign-in did not finish or the session expired. Sign in again or try manual import.",
            )
        except Exception as exc:
            if stage == "export":
                current.status = "results"
                current.export_failed = True
                return
            current.failed_stage = stage
            current.error = (
                error(
                    "download_failed",
                    "A broker download failed. Retry to continue from the failed step.",
                )
                if stage in {"login", "download"}
                else failure(exc)
            )
            current.status = "failed"
        finally:
            session.last_used = time.monotonic()

    def start_work(current: Run, stage: str) -> None:
        nonlocal job
        current.status = {"scan": "scanning", "login": "login", "download": "downloading"}.get(
            stage, "working"
        )
        if stage == "export":
            current.status = "exporting"
        current.error = None
        current.cancel.clear()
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
        run.staging = TemporaryDirectory(prefix="tax-ui-import-")
        if data.source == "etrade":
            run.reset_broker_progress()
            run.saved_session = saved_session()
            run.needs_login = not run.saved_session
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

    @app.post("/api/runs/{run_id}/files")
    async def upload_file(run_id: str, request: Request) -> dict[str, object]:
        current = find_run(run_id)
        if current.source != "manual" or current.status != "import" or current.report is not None:
            raise HTTPException(409, error("invalid_action", "Start a manual import first."))
        filename = unquote(request.headers.get("x-tax-filename", ""))
        if not safe_filename(filename):
            raise HTTPException(
                422, error("invalid_filename", "Choose a file with a supported name.")
            )
        if current.upload_count >= 50:
            raise HTTPException(413, error("upload_limit", "A run can upload up to 50 files."))
        inbox = current.inbox(input_dir)
        temp = inbox.parent / "upload"
        current.status = "uploading"
        received = 0
        current.upload_count += 1
        try:
            with temp.open("wb") as stream:
                async for chunk in request.stream():
                    received += len(chunk)
                    if (
                        received > MAX_FILE_SIZE
                        or current.uploaded_bytes + received > 512 * 1024**2
                    ):
                        raise HTTPException(
                            413,
                            error(
                                "upload_limit",
                                "Uploads are limited to 100 MiB per file and 512 MiB per run.",
                            ),
                        )
                    await asyncio.to_thread(stream.write, chunk)
            destination, reason = await asyncio.to_thread(stage_file, temp, inbox, filename)
            if destination is None:
                current.manifest = Manifest(
                    current.manifest.recognized,
                    (*current.manifest.ignored, (Path(filename), reason)),
                )
            else:
                current.manifest = Manifest(
                    (*current.manifest.recognized, destination), current.manifest.ignored
                )
                current.uploaded_bytes += received
        finally:
            temp.unlink(missing_ok=True)
            current.status = "import"
        return current.snapshot()

    @app.post("/api/runs/{run_id}/actions")
    async def action(run_id: str, data: Action) -> dict[str, object] | None:
        nonlocal run
        current = find_run(run_id)
        if data.action not in current.actions():
            raise HTTPException(409, error("invalid_action", "That action is not available yet."))
        if data.action == "discard":
            current.status = "uploading"
            if current.staging is not None:
                await asyncio.to_thread(current.staging.cleanup)
            run = None
            return None
        if data.action == "cancel":
            current.cancel.set()
            return current.snapshot()
        if data.action in {"login", "use_saved"}:
            start_work(current, "login" if data.action == "login" else "download")
        if data.action in {"export", "retry_export"}:
            if data.action == "export":
                current.fetch_confirmations = data.fetch_confirmations and current.source != "demo"
            start_work(current, "export")
        if data.action in {"preview", "retry"}:
            stage = "preview" if data.action == "preview" else current.failed_stage
            if stage == "preview" and (data.action == "retry" or current.status == "results"):
                stage = "preview_retry"
            if current.status == "results":
                current.report = None
                current.preview = None
                current.exports = None
                current.export_failed = False
                current.fetch_confirmations = False
            start_work(current, stage)
        elif data.action == "confirm":
            current.status = "results"
        elif data.action == "back_to_import":
            current.status = "import"
        elif data.action == "review":
            current.status = "review"
        return current.snapshot()

    @app.delete("/api/session/etrade", status_code=204)
    async def forget(_: Forget) -> Response:
        if busy():
            raise HTTPException(409, error("run_busy", "Wait for the active work to finish."))
        if saved_session():
            session_file.unlink()
        if run is not None and run.source == "etrade":
            run.needs_login = True
            run.saved_session = False
        return Response(status_code=204)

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

    @app.get("/api/runs/{run_id}/artifacts/{key}")
    async def artifact(run_id: str, key: str) -> FileResponse:
        current = find_run(run_id)
        exports = current.exports
        path = exports.artifacts.get(key) if exports else None
        if (
            path is None
            or exports is None
            or not path.is_file()
            or not path.resolve().is_relative_to(exports.directory)
            or path.resolve() != path
        ):
            raise HTTPException(404, error("artifact_not_found", "This export is not available."))
        return FileResponse(path, filename=path.name)

    @app.post("/api/quit", status_code=204)
    async def quit_wizard() -> Response:
        if busy():
            raise HTTPException(409, error("run_busy", "Wait for the active work to finish."))
        quit_app()
        return Response(status_code=204, headers={"Set-Cookie": f"{cookie}=; Max-Age=0; Path=/api"})

    return app
