"""Run the packaged browser flow against only local, synthetic broker data."""

import csv
import io
import os
import socket
import time
from pathlib import Path
from threading import Thread
from zipfile import ZipFile

import pdfplumber
import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright

from tax_engine.web.app import create_app


@pytest.mark.e2e
def test_demo_in_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    frontend = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if not (frontend / "index.html").is_file():
        pytest.skip("Build the frontend before running the browser demo")
    screenshots = os.environ.get("TAX_WIZARD_SCREENSHOTS")
    capture_dir = Path(screenshots).expanduser() if screenshots else None
    if capture_dir:
        capture_dir.mkdir(parents=True, exist_ok=True)

    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Demo must not contact the ECB or E-Trade")

    monkeypatch.setattr(
        "tax_engine.integrations.ecb_rates.ECBRateFetcher.get_rates_bulk", unexpected
    )
    monkeypatch.setattr("tax_engine.web.exports.download_missing", unexpected)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{sock.getsockname()[1]}"
        origin = f"http://{host}"
        app = create_app(
            host=host,
            token="browser-demo-test",
            input_dir=tmp_path / "personal",
            frontend=frontend,
            output_dir=tmp_path / "output",
        )
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 8
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                context.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(origin + "/")
                        else route.abort()
                    ),
                )
                context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
                page = context.new_page()

                def capture(name: str) -> None:
                    if capture_dir:
                        page.screenshot(path=capture_dir / f"{name}.png", full_page=True)

                page.goto(f"{origin}/#token=browser-demo-test")
                expect(page.get_by_role("button", name="Try the demo")).to_be_visible()
                assert "#token" not in page.url
                capture("01-year")
                page.get_by_role("button", name="Try the demo").click()
                expect(page.get_by_role("heading", name="Import demo records")).to_be_visible()
                capture("02-import")
                page.get_by_role("button", name="Calculate preview").click()
                expect(page.get_by_role("heading", name="Review your transactions")).to_be_visible(
                    timeout=15000
                )
                sale_date = page.get_by_role("cell", name="15.11.2021", exact=True)
                if not sale_date.is_visible():
                    activity = page.locator("section").filter(
                        has=page.get_by_role("heading", name="Activity in 2021")
                    )
                    activity.locator("summary").filter(has_text="Sales").last.click()
                expect(sale_date).to_be_visible()
                capture("03-review")
                confirm = page.get_by_role("button", name="Confirm review")
                confirm.scroll_into_view_if_needed()
                assert page.evaluate("window.scrollY") > 0
                confirm.click()
                expect(page.get_by_label("892 · Verluste")).to_have_value("-36,00")
                page.wait_for_function("window.scrollY === 0")
                page.get_by_role("button", name="Copy 892").click()
                expect(page.get_by_text("Copied 892.")).to_be_visible()
                assert page.evaluate("navigator.clipboard.readText()") == "-36,00"
                page.get_by_text("Show the sales behind 892").click()
                sale_detail = page.locator("details.sale").filter(
                    has=page.locator("summary").filter(has_text="15.02.2021")
                )
                sale_detail.locator("summary").click()
                expect(sale_detail.get_by_text("144.0000", exact=True)).to_be_visible()
                capture("04-results")
                page.get_by_role("button", name="Prepare exports").click()
                expect(page.get_by_role("link", name="Complete ZIP")).to_be_visible(timeout=25000)
                evidence = sale_detail.get_by_role("link", name="B-", exact=False).first
                expect(evidence).to_be_visible()
                citation = evidence.inner_text()
                capture("05-exports")

                files: dict[str, Path] = {}
                for label in (
                    "Tax report PDF",
                    "Merged evidence PDF",
                    "Complete ZIP",
                    "Transaction CSV",
                ):
                    with page.expect_download() as info:
                        page.get_by_role("link", name=label).click()
                    files[label] = info.value.path()
                with pdfplumber.open(files["Merged evidence PDF"]) as pdf:
                    assert "synthetic data, not for filing" in pdf.pages[0].extract_text()
                with pdfplumber.open(files["Tax report PDF"]) as pdf:
                    assert "129.20" in " ".join(p.extract_text() for p in pdf.pages)
                with ZipFile(files["Complete ZIP"]) as archive:
                    assert archive.testzip() is None
                    assert (
                        archive.read("source_data/transactions.csv")
                        == files["Transaction CSV"].read_bytes()
                    )
                    rows = list(
                        csv.DictReader(
                            io.StringIO(archive.read("source_data/transactions.csv").decode())
                        )
                    )
                    sale = next(
                        row for row in rows if row["date"] == "2021-02-15" and row["type"] == "SELL"
                    )
                    assert sale["shares"] == "4.5" and sale["source"] == "orders.xlsx"
                    assert sale["citation"].split(",")[0] == citation
                page.reload()
                expect(page.get_by_role("link", name="Complete ZIP")).to_be_visible()
                assert not (tmp_path / "personal").exists()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()
