from pathlib import Path
from types import TracebackType
from typing import Any

from .html import render_html
from .year_report import TaxYearReport


class PdfRenderer:
    """Renders HTML snippets to PDF, reusing a single browser for the whole bundle."""

    def __init__(self) -> None:
        # Typed loosely so the module imports without Playwright installed.
        self._playwright: Any = None
        self._browser: Any = None

    def __enter__(self) -> "PdfRenderer":
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch()
        except Exception:
            self._playwright.stop()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._playwright is not None:
            self._playwright.stop()

    def render(self, html: str, out_path: Path, landscape: bool = False) -> None:
        assert self._browser is not None, "renderer not started"
        page = self._browser.new_page()
        try:
            page.set_content(html)
            page.pdf(
                path=str(out_path),
                format="A4",
                landscape=landscape,
                margin={"top": "1.5cm", "bottom": "1.5cm", "left": "1.5cm", "right": "1.5cm"},
            )
        finally:
            page.close()


def write_pdf(report: TaxYearReport, path: Path) -> bool:
    try:
        with PdfRenderer() as renderer:
            renderer.render(render_html(report), path)
    except Exception as exc:
        print(f"Failed to generate PDF: {exc}")
        return False
    return True
