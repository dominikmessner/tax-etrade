import re
import time
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from tax_engine.cli_main import main as cli_main
from tax_engine.demo_inputs import create_demo_inputs, demo_rates
from tax_engine.integrations.ecb_rates import ECBRateFetcher, RateQuotes
from tax_engine.integrations.etrade.common import SessionError
from tax_engine.loaders import ESPP_CONFIRMATIONS_DIR
from tax_engine.models import EventType, StockEvent
from tax_engine.web import app as web
from tax_engine.web import exports as web_exports
from tax_engine.web import imports as web_imports
from tax_engine.web.preview import MAX_FILE_SIZE, _row_warnings, inspect_inputs
from tax_engine.workflow import load_inputs

HOST = "127.0.0.1:5678"
ORIGIN = f"http://{HOST}"
HEADERS = {"Origin": ORIGIN}
TOKEN = "test-only-token"


def client(tmp_path: Path) -> TestClient:
    return TestClient(
        web.create_app(
            host=HOST,
            token=TOKEN,
            input_dir=tmp_path / "input",
            frontend=tmp_path,
            output_dir=tmp_path / "output",
        ),
        base_url=ORIGIN,
    )


def authorize(api: TestClient) -> None:
    response = api.post("/api/bootstrap", json={"token": TOKEN}, headers=HEADERS)
    assert response.status_code == 204
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]


def start(api: TestClient, source: str) -> dict:
    response = api.post("/api/runs", json={"source": source}, headers=HEADERS)
    assert response.status_code == 201
    return response.json()


def act(api: TestClient, url: str, action: str):
    return api.post(url + "/actions", json={"action": action}, headers=HEADERS)


def wait_for(api: TestClient, url: str, status: str) -> dict:
    for _ in range(1000):
        state = api.get(url).json()
        if state["status"] == status:
            return state
        if state["status"] == "failed":
            pytest.fail(str(state["error"]))
        time.sleep(0.01)
    pytest.fail(f"Run did not enter {status}: {state}")


def test_local_authorization_and_csrf(tmp_path: Path) -> None:
    with client(tmp_path) as api:
        assert api.get("/api/wizard").status_code == 401
        assert api.get("/api/runs/a/report").status_code == 401
        assert api.get("/api/runs/a/events").status_code == 401
        assert api.get("/api/runs/a/artifacts/source").status_code == 401
        assert api.post("/api/runs", json={"source": "demo"}, headers=HEADERS).status_code == 401
        assert api.post("/api/bootstrap", json={"token": TOKEN}).status_code == 403
        assert (
            api.post(
                "/api/bootstrap",
                json={"token": TOKEN},
                headers={
                    "Origin": "https://unrelated.example",
                },
            ).status_code
            == 403
        )
        assert api.get("/api/wizard", headers={"Host": "unrelated.example"}).status_code == 403
        authorize(api)
        assert api.post("/api/bootstrap", json={"token": TOKEN}, headers=HEADERS).status_code == 401
        assert api.post("/api/runs", json={"source": "demo"}).status_code == 403
        assert api.get("/api/wizard").headers["cache-control"] == "no-store"
        assert api.get("/input/etrade_session.json").status_code == 404
        assert api.post("/api/quit", headers=HEADERS).status_code == 204
        assert api.get("/api/wizard").status_code == 401


def test_wizards_on_different_ports_keep_separate_browser_sessions(tmp_path: Path) -> None:
    other_host = "127.0.0.1:5679"
    other_origin = f"http://{other_host}"
    other_app = web.create_app(
        host=other_host, token=TOKEN, input_dir=tmp_path / "input", frontend=tmp_path
    )
    with client(tmp_path) as first, TestClient(other_app, base_url=other_origin) as second:
        authorize(first)
        second.cookies.update(first.cookies)
        assert second.get("/api/wizard").status_code == 401
        response = second.post(
            "/api/bootstrap", json={"token": TOKEN}, headers={"Origin": other_origin}
        )
        assert response.status_code == 204
        first.cookies.update(second.cookies)
        assert first.get("/api/wizard").status_code == 200
        assert second.get("/api/wizard").status_code == 200


def test_run_defaults_and_authoritative_transitions(tmp_path: Path, monkeypatch) -> None:
    ready = Event()
    finish = Event()

    def slow_preview(*_args) -> SimpleNamespace:
        ready.set()
        assert finish.wait(5)
        return SimpleNamespace(as_dict=lambda: {"gains": "23.45"})

    monkeypatch.setattr(web, "build_preview", slow_preview)
    with client(tmp_path) as api:
        authorize(api)
        defaults = api.get("/api/wizard").json()
        assert defaults["default_year"] == date.today().year - 1
        assert defaults["current_year"] == date.today().year
        assert defaults["demo_year"] == 2021
        demo = start(api, "demo")
        assert demo["year"] == 2021
        url = f"/api/runs/{demo['id']}"
        assert api.post("/api/runs", json={"source": "demo"}, headers=HEADERS).status_code == 409
        assert api.get(url + "/report").status_code == 409
        assert act(api, url, "confirm").status_code == 409
        try:
            assert act(api, url, "preview").json()["status"] == "working"
            assert ready.wait(5)
            assert api.get("/api/wizard").json()["run"]["status"] == "working"
            assert act(api, url, "preview").status_code == 409
            assert api.post("/api/quit", headers=HEADERS).status_code == 409
        finally:
            finish.set()
        wait_for(api, url, "review")
        assert act(api, url, "back_to_import").json()["actions"] == ["review", "discard"]
        assert act(api, url, "preview").status_code == 409
        assert act(api, url, "review").json()["status"] == "review"
        assert act(api, url, "confirm").json()["status"] == "results"
        assert act(api, url, "review").json()["status"] == "review"
        assert api.get(url + "/report").json()["gains"] == "23.45"
        assert act(api, url, "discard").json() is None
        assert api.get(url + "/report").status_code == 404
        assert start(api, "existing")["year"] == date.today().year - 1


def test_wizard_accepts_current_year_but_not_a_future_year(tmp_path: Path) -> None:
    year = date.today().year
    with client(tmp_path) as api:
        authorize(api)
        assert (
            api.post(
                "/api/runs", json={"source": "existing", "year": year + 1}, headers=HEADERS
            ).status_code
            == 422
        )
        response = api.post("/api/runs", json={"source": "existing", "year": year}, headers=HEADERS)
        assert response.status_code == 201
        assert response.json()["year"] == year


def test_manual_upload_rejects_renamed_duplicate_rsu_pdf(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(web_imports, "classify_pdf", lambda _, name: Path("rsu") / name)
    with client(tmp_path) as api:
        authorize(api)
        run = start(api, "manual")
        url = f"/api/runs/{run['id']}/files"
        for name in ("first.pdf", "copy.pdf", "different.pdf"):
            uploaded = api.post(
                url,
                content=b"different bytes" if name == "different.pdf" else b"same PDF bytes",
                headers={**HEADERS, "X-Tax-Filename": name},
            )
            assert uploaded.status_code == 200
        assert uploaded.json()["recognized"] == ["rsu/first.pdf", "rsu/different.pdf"]
        assert uploaded.json()["ignored"] == [
            {"file": "copy.pdf", "reason": "An identical RSU confirmation is already staged."}
        ]


def test_retry_refreshes_existing_inputs(tmp_path: Path, monkeypatch) -> None:
    def preview(year, demo, root, manifest, workspace):
        if Path("orders/orders.xlsx") not in manifest.recognized:
            raise ValueError("Cannot sell shares without recorded holdings")
        return SimpleNamespace(as_dict=dict)

    monkeypatch.setattr(web, "build_preview", preview)
    with client(tmp_path) as api:
        authorize(api)
        run = start(api, "existing")
        url = f"/api/runs/{run['id']}"
        wait_for(api, url, "import")
        assert act(api, url, "preview").status_code == 200
        assert wait_for(api, url, "failed")["error"]["code"] == "missing_history"
        added = tmp_path / "input/orders/orders.xlsx"
        added.parent.mkdir(parents=True)
        added.touch()
        assert act(api, url, "retry").status_code == 200
        assert wait_for(api, url, "review")["recognized"] == ["orders/orders.xlsx"]


def test_preview_rejects_unreadable_options_confirmation(tmp_path: Path) -> None:
    options = tmp_path / "input/options"
    options.mkdir(parents=True)
    (options / "bad.pdf").write_bytes(b"not a PDF")
    with client(tmp_path) as api:
        authorize(api)
        run = start(api, "existing")
        url = f"/api/runs/{run['id']}"
        wait_for(api, url, "import")
        assert act(api, url, "preview").status_code == 200
        failure = wait_for(api, url, "failed")["error"]
        assert failure["code"] == "unreadable_options"
        assert "bad.pdf" in failure["message"]


def test_manifest_pdf_matching_agrees_with_loaders(tmp_path: Path) -> None:
    options = tmp_path / "options"
    options.mkdir()
    for name in ("lower.pdf", "upper.PDF"):
        (options / name).touch()
    assert set(inspect_inputs(tmp_path).recognized) == {
        path.relative_to(tmp_path) for path in options.glob("*.pdf")
    }


def test_transaction_warnings_name_the_missing_etrade_file(tmp_path: Path) -> None:
    file = tmp_path / "orders" / "orders.xlsx"
    event = StockEvent(
        date(2021, 2, 15), EventType.SELL, Decimal(1), Decimal(20), source_document=str(file)
    )
    messages = _row_warnings(tmp_path, event)
    assert "stock name or ticker is not recorded" in messages[0]
    assert "E-Trade file orders/orders.xlsx is missing" in messages[1]
    file.parent.mkdir()
    file.touch()
    assert _row_warnings(tmp_path, event) == messages[:1]
    event.symbol = "DEMO"
    assert _row_warnings(tmp_path, event) == []
    event.source_document = None
    assert "No E-Trade sell orders workbook" in _row_warnings(tmp_path, event)[0]


def test_manifest_only_includes_supported_files(tmp_path: Path) -> None:
    root = tmp_path / "input"
    (root / "orders").mkdir(parents=True)
    (root / "orders/orders.xlsx").touch()
    (root / "etrade_session.json").touch()
    (root / "options").mkdir()
    (root / "options/linked.pdf").symlink_to(root / "orders/orders.xlsx")
    big = root / "options/large.pdf"
    with big.open("wb") as stream:
        stream.truncate(MAX_FILE_SIZE + 1)
    result = inspect_inputs(root)
    assert result.recognized == (Path("orders/orders.xlsx"),)
    ignored = {path.as_posix(): reason for path, reason in result.ignored}
    assert "not a supported" in ignored["etrade_session.json"].lower()
    assert "symbolic links" in ignored["options/linked.pdf"].lower()
    assert "100 MiB" in ignored["options/large.pdf"]


def test_partial_exports_keep_registered_files_and_require_explicit_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(
        web, "build_preview", lambda *_: SimpleNamespace(as_dict=lambda: {"net": "0"})
    )
    sessions = []

    def generate(preview, exports, year, session_file):
        sessions.append(session_file)
        exports.attempts += 1
        path = exports.directory / ("report.pdf" if exports.attempts == 1 else "bundle.zip")
        path.write_text(str(year))
        exports.artifacts["report" if exports.attempts == 1 else "zip"] = path
        exports.complete = exports.attempts > 1

    monkeypatch.setattr(web, "prepare_exports", generate)
    with client(tmp_path) as api:
        authorize(api)
        run = start(api, "demo")
        url = f"/api/runs/{run['id']}"
        assert act(api, url, "export").status_code == 409
        assert act(api, url, "preview").status_code == 200
        wait_for(api, url, "review")
        assert act(api, url, "confirm").status_code == 200
        assert (
            api.post(
                url + "/actions",
                json={"action": "export", "fetch_confirmations": True},
                headers=HEADERS,
            ).status_code
            == 200
        )
        state = wait_for(api, url, "results")
        assert state["export"]["failed"]
        assert state["export"]["artifacts"] == ["report"]
        assert api.get(url + "/artifacts/report").text == "2021"
        assert api.get(url + "/artifacts/zip").status_code == 404
        assert api.get(url + "/artifacts/etrade_session.json").status_code == 404
        assert act(api, url, "retry_export").status_code == 200
        final = wait_for(api, url, "results")
        assert final["export"]["complete"]
        assert final["export"]["location"] == state["export"]["location"]
        assert final["export"]["artifacts"] == ["report", "zip"]
        assert sessions == [None, None]
        assert act(api, url, "discard").status_code == 200
        assert api.get(url + "/artifacts/report").status_code == 404
        assert Path(final["export"]["location"]).is_dir()


def test_manual_upload_sniffs_workbook_and_never_reads_existing_input(tmp_path, monkeypatch):
    book = Workbook()
    book.active.append(["Execution Date", "Sold Qty.", "Execution Price"])
    contents = BytesIO()
    book.save(contents)
    captured = []

    def preview(year, demo, root, manifest, workspace):
        captured.append(root)
        assert root != tmp_path / "input"
        assert tuple(path.as_posix() for path in manifest.recognized) == ("orders/orders.xlsx",)
        assert (root / "orders/orders.xlsx").read_bytes() == contents.getvalue()
        return SimpleNamespace(as_dict=lambda: {"gains": "0"})

    monkeypatch.setattr(web, "build_preview", preview)
    with client(tmp_path) as api:
        authorize(api)
        run = start(api, "manual")
        url = f"/api/runs/{run['id']}"

        def upload(name, body):
            return api.post(
                url + "/files", content=body, headers={**HEADERS, "X-Tax-Filename": name}
            )

        assert upload("..%2Forders.xlsx", b"").status_code == 422
        assert (
            upload("etrade_session.json", b"{}").json()["ignored"][0]["file"]
            == "etrade_session.json"
        )
        assert upload("benefit-history.xlsx", contents.getvalue()).json()["recognized"] == [
            "orders/orders.xlsx"
        ]
        assert (
            "already staged"
            in upload("renamed.xlsx", contents.getvalue()).json()["ignored"][1]["reason"]
        )
        assert act(api, url, "preview").status_code == 200
        wait_for(api, url, "review")
        assert api.get(url + "/report").json()["gains"] == "0"
        assert act(api, url, "discard").status_code == 200
    assert not captured[0].exists()
    assert not (tmp_path / "input").exists()


def test_etrade_expiry_login_resume_cancel_and_forget(tmp_path, monkeypatch):
    saved = tmp_path / "input" / "etrade_session.json"
    saved.parent.mkdir()
    saved.write_text("{}")
    started = Event()
    continue_download = Event()
    calls = []

    def login(session, *, checkpoint):
        checkpoint()
        assert session == saved
        calls.append("login")

    def download(step, inbox, session, progress, *, input_dir):
        assert inbox != saved.parent
        assert session == saved
        assert input_dir == saved.parent
        calls.append(step)
        if step == "orders" and calls.count("orders") == 1:
            raise SessionError("expired")
        if step == "options" and calls.count("options") == 1:
            started.set()
            assert continue_download.wait(5)
            progress(1, 3)
        return None if step == "rsu" else 3

    monkeypatch.setattr(web, "stockplan_account", lambda _: "account-a")
    monkeypatch.setattr(web, "login", login)
    monkeypatch.setattr(web, "download_step", download)
    with client(tmp_path) as api:
        authorize(api)
        run = start(api, "etrade")
        url = f"/api/runs/{run['id']}"
        assert "use_saved" in run["actions"]
        assert act(api, url, "use_saved").status_code == 200
        state = wait_for(api, url, "import")
        assert state["error"]["code"] == "sign_in_required"
        assert "use_saved" not in state["actions"]
        assert state["progress"][0]["state"] == "complete"
        try:
            assert act(api, url, "login").json()["status"] == "login"
            assert started.wait(5)
            assert api.get("/api/wizard").json()["run"]["status"] == "downloading"
            assert act(api, url, "login").status_code == 409
            assert act(api, url, "cancel").status_code == 200
        finally:
            continue_download.set()
        assert wait_for(api, url, "import")["error"]["code"] == "import_paused"
        assert act(api, url, "use_saved").status_code == 200
        state = wait_for(api, url, "import")
        assert state["progress"][-1]["state"] == "skipped"
        assert calls == ["benefit", "orders", "login", "orders", "options", "options", "rsu"]
        assert (
            api.request(
                "DELETE", "/api/session/etrade", headers=HEADERS, json={"confirm": True}
            ).status_code
            == 204
        )
        assert not saved.exists()


def test_etrade_switching_accounts_restarts_without_prior_downloads(tmp_path, monkeypatch):
    saved = tmp_path / "input" / "etrade_session.json"
    saved.parent.mkdir()
    saved.write_text("{}")
    account = "account-a"
    calls = []

    def login(session, *, checkpoint):
        nonlocal account
        checkpoint()
        account = "account-b"

    def download(step, inbox, session, progress, *, input_dir):
        calls.append((account, step))
        if account == "account-a":
            inbox.mkdir(exist_ok=True)
            (inbox / f"{step}.part").touch()
            if step == "options":
                raise SessionError("expired")
        else:
            assert not inbox.exists()
        return 1

    monkeypatch.setattr(web, "stockplan_account", lambda _: account)
    monkeypatch.setattr(web, "login", login)
    monkeypatch.setattr(web, "download_step", download)
    with client(tmp_path) as api:
        authorize(api)
        run = start(api, "etrade")
        url = f"/api/runs/{run['id']}"
        assert act(api, url, "use_saved").status_code == 200
        state = wait_for(api, url, "import")
        assert state["error"]["code"] == "sign_in_required"
        assert [step["state"] for step in state["progress"]] == [
            "complete",
            "complete",
            "paused",
            "pending",
        ]
        assert act(api, url, "login").status_code == 200
        state = wait_for(api, url, "import")
        assert state["error"] is None
        assert calls == [
            ("account-a", "benefit"),
            ("account-a", "orders"),
            ("account-a", "options"),
            ("account-b", "benefit"),
            ("account-b", "orders"),
            ("account-b", "options"),
            ("account-b", "rsu"),
        ]


@pytest.mark.e2e
def test_offline_demo_preview(tmp_path: Path, monkeypatch) -> None:
    def unexpected(*_args):
        pytest.fail("Demo read personal inputs or tried to resolve live rates")

    monkeypatch.setattr(web, "inspect_inputs", unexpected)
    monkeypatch.setattr(
        "tax_engine.integrations.ecb_rates.ECBRateFetcher.get_rates_bulk", unexpected
    )
    with client(tmp_path) as api:
        authorize(api)
        demo = start(api, "demo")
        url = f"/api/runs/{demo['id']}"
        assert act(api, url, "preview").status_code == 200
        wait_for(api, url, "review")
        preview = api.get(url + "/report").json()
        assert preview["opening_shares"] == "20"
        assert preview["opening_average_eur"] == "40.0000"
        assert [preview[key] for key in ("gains", "losses", "net")] == [
            "165.2000",
            "-36.0000",
            "129.2000",
        ]
        assert preview["excluded"] == 1
        assert [row["date"] for row in preview["earlier"]] == ["2020-11-27"]
        assert preview["transactions"][0]["source"]["rows"] == [3, 4]
        assert not (tmp_path / "input").exists()


@pytest.mark.e2e
def test_recalculate_reads_published_rates_and_requires_review(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "input"
    create_demo_inputs(path)
    sale_day = date(2021, 11, 15)
    rates = demo_rates(list({event.event_date for event in load_inputs(path, 2021)}))
    published_rate = rates.pop(sale_day)
    rates[date(2021, 11, 12)] = Decimal("0.80")
    monkeypatch.setattr(ECBRateFetcher, "_rate_cache", {})
    monkeypatch.setattr(
        ECBRateFetcher,
        "_fetch_rates_for_period",
        lambda start, end: {day: rate for day, rate in rates.items() if start <= day <= end},
    )
    with client(tmp_path) as api:
        authorize(api)
        run = api.post("/api/runs", json={"source": "existing", "year": 2021}, headers=HEADERS)
        url = f"/api/runs/{run.json()['id']}"
        wait_for(api, url, "import")
        assert act(api, url, "preview").status_code == 200
        wait_for(api, url, "review")
        preview = api.get(url + "/report").json()
        assert preview["fx_pending"] is True
        sale = next(row for row in preview["transactions"] if row["date"] == sale_day.isoformat())
        assert sale["fx_pending"] is True
        assert sale["price_eur"] == "48.0000"
        assert any(
            "exchange rate" in warning and "provisional" in warning for warning in sale["warnings"]
        )
        assert preview["display"]["net"] == "99.20"
        assert (confirmed := act(api, url, "confirm").json())["status"] == "results"
        assert "preview" in confirmed["actions"]
        assert sale_day not in ECBRateFetcher._rate_cache
        rates[sale_day] = published_rate

        assert api.get("/api/wizard").json()["run"] == confirmed
        assert api.get(url + "/report").json() == preview
        assert act(api, url, "review").json()["status"] == "review"
        assert api.get(url + "/report").json() == preview
        assert act(api, url, "confirm").json()["status"] == "results"
        assert act(api, url, "preview").json()["status"] == "working"
        wait_for(api, url, "review")
        updated = api.get(url + "/report").json()
        assert updated["fx_pending"] is False
        sale = next(row for row in updated["transactions"] if row["date"] == sale_day.isoformat())
        assert sale["fx_pending"] is False
        assert sale["price_eur"] == "54.0000"
        assert not any("exchange rate" in warning for warning in sale["warnings"])
        assert updated["display"]["net"] == "129.20"
        assert "preview" not in act(api, url, "confirm").json()["actions"]


@pytest.mark.e2e
def test_recalculate_stages_original_inputs_without_reusing_prior_export(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "input"
    create_demo_inputs(path)
    confirmation = ESPP_CONFIRMATIONS_DIR / "ESPP_Confirmation_2021-05-28_102.pdf"
    pdf = (path / confirmation).read_bytes()
    (path / confirmation).unlink()
    sale_day = date(2021, 11, 15)
    rates = demo_rates(list({event.event_date for event in load_inputs(path, 2021)}))
    published_rate = rates.pop(sale_day)
    rates[date(2021, 11, 12)] = Decimal("0.80")
    monkeypatch.setattr(ECBRateFetcher, "_rate_cache", {})
    monkeypatch.setattr(
        ECBRateFetcher,
        "_fetch_rates_for_period",
        lambda start, end: {day: rate for day, rate in rates.items() if start <= day <= end},
    )
    monkeypatch.setattr(web_exports, "login", lambda *_: None)

    def download(_dates, reviewed, *, session_file):
        destination = reviewed / confirmation
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(pdf)

    monkeypatch.setattr(web_exports, "download_missing", download)
    with client(tmp_path) as api:
        authorize(api)
        run = api.post("/api/runs", json={"source": "existing", "year": 2021}, headers=HEADERS)
        url = f"/api/runs/{run.json()['id']}"
        wait_for(api, url, "import")
        assert act(api, url, "preview").status_code == 200
        wait_for(api, url, "review")
        assert act(api, url, "confirm").status_code == 200
        assert (
            api.post(
                url + "/actions",
                json={"action": "export", "fetch_confirmations": True},
                headers=HEADERS,
            ).status_code
            == 200
        )
        exported = wait_for(api, url, "results")["export"]
        assert exported["complete"]
        original_zip = next(Path(exported["location"]).rglob("*.zip"))
        original_bytes = original_zip.read_bytes()

        def purchase_confirmation() -> dict | None:
            report = api.get(url + "/report").json()
            return next(row for row in report["transactions"] if row["type"] == "BUY")[
                "confirmation"
            ]

        assert purchase_confirmation() == {
            "file": confirmation.as_posix(),
            "sheet": None,
            "rows": [],
        }
        rates[sale_day] = published_rate
        assert api.get("/api/wizard").json()["run"]["export"] == exported
        assert act(api, url, "preview").json()["status"] == "working"
        assert wait_for(api, url, "review")["export"]["location"] is None
        assert purchase_confirmation() is None
        assert api.get(url + "/artifacts/zip").status_code == 404
        assert act(api, url, "export").status_code == 409
        assert act(api, url, "confirm").status_code == 200
        assert act(api, url, "export").status_code == 200
        reexported = wait_for(api, url, "results")["export"]
        assert reexported["complete"]
        assert reexported["location"] != exported["location"]
        assert original_zip.read_bytes() == original_bytes
        assert purchase_confirmation() is None


@pytest.mark.e2e
def test_existing_files_preview_matches_cli(tmp_path: Path, monkeypatch, capsys) -> None:
    path = tmp_path / "input"
    create_demo_inputs(path)

    def get_rates(dates, **_):
        quotes = RateQuotes()
        quotes.update(demo_rates(dates))
        return quotes

    monkeypatch.setattr(ECBRateFetcher, "get_rates_bulk", get_rates)
    monkeypatch.setattr("tax_engine.pipeline.write_pdf", lambda *_args: True)
    assert cli_main(["--input-dir", str(path), "--year", "2021", "--no-bundle"]) == 0
    cli_lines = capsys.readouterr().out.splitlines()

    with client(tmp_path) as api:
        authorize(api)
        run = api.post(
            "/api/runs", json={"source": "existing", "year": 2021}, headers=HEADERS
        ).json()
        url = f"/api/runs/{run['id']}"
        manifest = wait_for(api, url, "import")
        assert "orders/orders.xlsx" in manifest["recognized"]
        assert act(api, url, "preview").status_code == 200
        wait_for(api, url, "review")
        preview = api.get(url + "/report").json()

    year_summary = next(line for line in cli_lines if line.startswith("2021 "))
    opening = next(line for line in cli_lines if line.startswith("01.01.2021"))
    assert [preview["display"][key] for key in ("gains", "losses", "net")] == re.findall(
        r"€\s*(-?[\d,.]+)", year_summary
    )[:3]
    position, _, average = opening.partition("€")
    assert preview["opening_shares"] == position.split()[-1]
    assert preview["opening_average_eur"] == average.strip()
