from contextlib import redirect_stdout
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fnmatch import fnmatch
from os import devnull
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from ..demo_inputs import NOTICE, create_demo_inputs, demo_rates
from ..integrations.ecb_rates import ECBRateFetcher
from ..loaders import ESPP_CONFIRMATIONS_DIR, ESPP_FILE, OPTIONS_DIR, ORDERS_FILE, RSU_DIR
from ..models import ProcessedEvent, SourceReference, StockEvent
from ..reporting.year_report import build_year_report
from ..workflow import calculate_year, load_inputs, select_year

MAX_FILE_SIZE = 100 * 1024 * 1024
PROVISIONAL_NOTICE = (
    "This tax year is not finished. This provisional result covers only transactions to date."
)
FX_NOTICE = (
    "The ECB has not yet published exchange rates through all transaction dates. "
    "The affected amounts use the last published rate and are provisional."
)


class PreviewRates:
    def __init__(self, demo: bool) -> None:
        self.demo = demo
        self.provisional_dates: set[date] = set()

    def __call__(self, dates: list[date]) -> dict[date, Decimal]:
        if self.demo:
            return demo_rates(dates)
        quotes = ECBRateFetcher.get_rates_bulk(dates, check_publication=True)
        self.provisional_dates = quotes.provisional_dates
        return quotes


def same_figures(before: dict[str, object] | None, after: dict[str, object]) -> bool:
    if before is None:
        return False
    totals = ("opening_shares", "opening_average_eur", "gains", "losses", "net")
    if any(before[key] != after[key] for key in totals):
        return False

    def figures(report: dict[str, object], group: str) -> list[tuple[object, ...]]:
        rows = report[group]
        assert isinstance(rows, list)
        fields = ("date", "type", "shares", "price_eur", "realized")
        return [tuple(row.get(field) for field in fields) for row in rows]

    return all(
        figures(before, group) == figures(after, group) for group in ("earlier", "transactions")
    )


@dataclass(frozen=True)
class Manifest:
    recognized: tuple[Path, ...]
    ignored: tuple[tuple[Path, str], ...]


def is_recognized(path: Path) -> bool:
    return path in (ESPP_FILE, ORDERS_FILE) or (
        path.parent in (ESPP_CONFIRMATIONS_DIR, OPTIONS_DIR, RSU_DIR)
        and fnmatch(path.name, "*.pdf")
    )


def inspect_inputs(root: Path) -> Manifest:
    recognized: list[Path] = []
    ignored: list[tuple[Path, str]] = []
    data_dirs = {ESPP_FILE.parent, ORDERS_FILE.parent, OPTIONS_DIR, RSU_DIR, ESPP_CONFIRMATIONS_DIR}

    def inspect(directory: Path) -> None:
        for entry in sorted(directory.iterdir()):
            path = entry.relative_to(root)
            if entry.is_symlink():
                ignored.append((path, "Symbolic links are not imported."))
            elif entry.is_dir() and path in data_dirs:
                inspect(entry)
            elif not is_recognized(path) or not entry.is_file():
                ignored.append((path, "Not a supported broker export in this location."))
            elif entry.stat().st_size > MAX_FILE_SIZE:
                ignored.append((path, "Larger than the 100 MiB input limit."))
            else:
                recognized.append(path)

    if root.is_symlink():
        ignored.append((Path(root.name), "Symbolic links are not imported."))
    elif root.is_dir():
        inspect(root)
    return Manifest(tuple(recognized), tuple(ignored))


def _stage(root: Path, target: Path, manifest: Manifest) -> None:
    resolved_root = root.resolve(strict=True) if manifest.recognized else root
    for relative in manifest.recognized:
        source = root / relative
        if (
            root.is_symlink()
            or source.resolve(strict=True) != resolved_root / relative
            or source.is_symlink()
            or not source.is_file()
            or source.stat().st_size > MAX_FILE_SIZE
        ):
            raise OSError("Input changed since inspection")
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source, destination)


def _reference(path: Path, ref: SourceReference | None) -> dict[str, object] | None:
    if ref is None:
        return None
    return {
        "file": Path(ref.document).relative_to(path).as_posix(),
        "sheet": ref.sheet,
        "rows": ref.rows,
    }


def _row_warnings(path: Path, event: StockEvent) -> list[str]:
    refs = event.evidence
    warnings = []
    if not event.symbol:
        warnings.append(
            "The stock name or ticker is not recorded. Check that this transaction "
            "is for the same stock as the others."
        )
    if refs is None:
        document = {
            "BUY": "Benefit History workbook for this purchase",
            "VEST": "Benefit History workbook or RSU release PDF for this release",
            "EXERCISE": "option exercise PDF for this exercise",
            "SELL": "sell orders workbook or option exercise PDF for this sale",
        }[event.event_type.value]
        warnings.append(f"No E-Trade {document} is linked. Check your broker records.")
    else:
        for ref in (refs.original, refs.confirmation):
            if ref is not None and not Path(ref.document).is_file():
                file = Path(ref.document).relative_to(path).as_posix()
                warnings.append(f"The E-Trade file {file} is missing. Check your broker records.")
    return warnings


def _row(path: Path, pe: ProcessedEvent, provisional_dates: set[date]) -> dict[str, object]:
    event = pe.event
    refs = event.evidence
    warnings = _row_warnings(path, event)
    if event.event_date in provisional_dates:
        warnings.append(
            "The ECB has not published an exchange rate this recent yet. "
            "This amount uses the last published rate and is provisional."
        )
    return {
        "date": event.event_date.isoformat(),
        "type": event.event_type.value,
        "shares": str(event.shares),
        "price_eur": str(event.price_eur),
        "source": _reference(path, refs.original if refs else None),
        "confirmation": _reference(path, refs.confirmation if refs else None),
        "warnings": warnings,
    }


def build_preview(year: int, demo: bool, root: Path, manifest: Manifest) -> dict[str, object]:
    # Legacy parsers print diagnostic paths and values for CLI users.
    with TemporaryDirectory(prefix="tax-ui-") as directory, open(devnull, "w") as quiet:
        path = Path(directory) / "input"
        with redirect_stdout(quiet):
            if demo:
                create_demo_inputs(path)
            else:
                path.mkdir()
                _stage(root, path, manifest)
            today = date.today()
            cutoff = today if year == today.year else None
            inputs = select_year(
                load_inputs(path, year, require_readable_options=True), year, through=cutoff
            )
            rates = PreviewRates(demo)
            result = calculate_year(inputs, year, rates)
            notice = NOTICE if demo else PROVISIONAL_NOTICE if cutoff else ""
            if rates.provisional_dates:
                notice = " ".join(filter(None, (notice, FX_NOTICE)))
            report = build_year_report(result, year, with_evidence=True, notice=notice)

        summary = report.summaries[0]
        rows = report.supporting_transactions + report.transactions
        symbol = next((pe.event.symbol for pe in result.transactions if pe.event.symbol), None)
        return {
            "symbol": symbol,
            "date_range": [
                rows[0].event.event_date.isoformat(),
                rows[-1].event.event_date.isoformat(),
            ],
            "excluded": inputs.excluded,
            "fx_pending": bool(rates.provisional_dates),
            "opening_shares": str(report.opening.total_shares),
            "opening_average_eur": str(report.opening.avg_cost_eur),
            "gains": str(summary.total_gains),
            "losses": str(summary.total_losses),
            "net": str(summary.net_gain_loss),
            "display": {
                "gains": f"{summary.total_gains:.2f}",
                "losses": f"{summary.total_losses:.2f}",
                "net": f"{summary.net_gain_loss:.2f}",
            },
            "earlier": [
                _row(path, row, rates.provisional_dates) for row in report.supporting_transactions
            ],
            "transactions": [
                _row(path, row, rates.provisional_dates) for row in report.transactions
            ],
        }
