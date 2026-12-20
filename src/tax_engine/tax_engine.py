"""Compatibility API. New callers can use domain.calculate and the reporting modules."""

from pathlib import Path

from .domain.calculator import Calculator
from .domain.calculator import event_sort_key as event_sort_key
from .evidence import EvidenceIndex
from .reporting import console
from .reporting.year_report import build_year_report


class TaxEngine(Calculator):
    def print_ledger(self, year: int | None = None, evidence: EvidenceIndex | None = None) -> None:
        console.print_ledger(build_year_report(self.result(), year, evidence))

    def print_tax_summary(self, year: int | None = None) -> None:
        console.print_tax_summary(build_year_report(self.result(), year))

    def generate_html_content(
        self, year: int | None = None, evidence: EvidenceIndex | None = None
    ) -> str:
        from .reporting.html import render_html

        return render_html(build_year_report(self.result(), year, evidence))

    def generate_pdf_report(
        self, filepath: str, year: int | None = None, evidence: EvidenceIndex | None = None
    ) -> bool:
        from .reporting.pdf import write_pdf

        return write_pdf(build_year_report(self.result(), year, evidence), Path(filepath))
