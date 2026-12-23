from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp

from ..evidence.confirmations import (
    attach_confirmations,
    dates_by_type,
    download_missing,
    missing_confirmations,
)
from ..integrations.etrade.login import login
from ..reporting.bundle import write_bundle
from ..reporting.year_report import build_year_report
from .preview import Preview

REQUIRED_ARTIFACTS = {"report", "merged", "zip", "transactions"}


@dataclass
class Exports:
    directory: Path
    attempts: int = 0
    artifacts: dict[str, Path] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    complete: bool = False

    @classmethod
    def create(cls, output_root: Path, year: int, demo: bool) -> "Exports":
        parent = (output_root / ("demo" if demo else "filings")).resolve()
        parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return cls(Path(mkdtemp(prefix=f"{year}-{stamp}-", dir=parent)))


def prepare_exports(
    preview: Preview, exports: Exports, year: int, session_file: Path | None
) -> None:
    if exports.attempts == 0:
        events = list(preview.result.transactions)
        missing = missing_confirmations(events, year)
        if session_file is not None and missing:
            try:
                if not session_file.exists():
                    login(session_file)
                download_missing(dates_by_type(missing), preview.path, session_file=session_file)
                attach_confirmations([pe.event for pe in events], preview.path)
            except Exception:
                exports.warnings.append(
                    "We could not finish downloading the E-Trade confirmation PDFs."
                )
        if missing_confirmations(events, year):
            exports.warnings.append(
                "Some E-Trade confirmation PDFs are missing. The report shows where to find those transactions in your E-Trade spreadsheet instead."
            )
        preview.report = build_year_report(
            preview.result, year, with_evidence=True, notice=preview.report.notice
        )
        preview.numbered = True
    exports.attempts += 1
    attempt = exports.directory / f"documents-{exports.attempts}"
    try:
        result = write_bundle(preview.report, attempt, register=exports.artifacts.__setitem__)
    except Exception:
        exports.complete = False
    else:
        exports.complete = REQUIRED_ARTIFACTS.issubset(exports.artifacts)
        if result.warnings:
            warning = (
                "Some evidence could not be included in the bundle. See its summary for details."
            )
            if warning not in exports.warnings:
                exports.warnings.append(warning)
