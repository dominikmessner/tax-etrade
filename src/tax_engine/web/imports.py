import re
from collections.abc import Callable
from filecmp import cmp
from pathlib import Path, PureWindowsPath
from shutil import move

import pdfplumber
from openpyxl import load_workbook

from ..integrations.etrade.common import download_confirmations
from ..integrations.etrade.download_all import needs_rsu_fallback
from ..integrations.etrade.download_espp import download_benefit_history
from ..integrations.etrade.download_orders import download_orders
from ..loaders import ESPP_CONFIRMATIONS_DIR, ESPP_FILE, OPTIONS_DIR, ORDERS_FILE, RSU_DIR
from .preview import MAX_FILE_SIZE

STEPS = {
    "benefit": "Benefit History",
    "orders": "Sell orders",
    "options": "Option exercise confirmations",
    "rsu": "RSU release confirmations (fallback)",
}


def safe_filename(name: str) -> bool:
    path = PureWindowsPath(name)
    return (
        bool(name)
        and len(name) <= 200
        and path.name == name
        and not path.is_reserved()
        and name not in {".", ".."}
        and not any(ord(character) < 32 or character in '<>:"/\\|?*' for character in name)
        and not name.endswith((".", " "))
    )


def classify_workbook(path: Path, name: str) -> Path | None:
    with path.open("rb") as stream:
        book = load_workbook(stream, read_only=True, data_only=True)
        try:
            for sheet in book:
                first_row = next(sheet.values, ())
                headers = {str(value).strip().casefold() for value in first_row}
                if {"sold qty.", "execution price"} <= headers:
                    return ORDERS_FILE
                if {"purchased qty.", "purchase date fmv"} <= headers or (
                    sheet.title == "Restricted Stock" and {"record type", "grant number"} <= headers
                ):
                    return ESPP_FILE
        finally:
            book.close()
    if re.match(r"^benefit[ _-]*history", name, re.I):
        return ESPP_FILE
    if re.match(r"^(?:sell[ _-]*)?orders?", name, re.I):
        return ORDERS_FILE
    return None


def classify_pdf(path: Path, name: str) -> Path | None:
    with pdfplumber.open(path) as pdf:
        if not pdf.pages:
            return None
        text = (pdf.pages[0].extract_text() or "").casefold()
    safe_name = Path(name).stem + ".pdf"
    for folder, markers in (
        (OPTIONS_DIR, ("exercise date", "shares exercised")),
        (RSU_DIR, ("release date", "shares released")),
        (ESPP_CONFIRMATIONS_DIR, ("purchase date", "shares purchased")),
    ):
        if all(marker in text for marker in markers):
            return folder / safe_name
    for folder, prefix in (
        (OPTIONS_DIR, r"options?[ _-]*confirmation"),
        (RSU_DIR, r"rsu[ _-]*confirmation"),
        (ESPP_CONFIRMATIONS_DIR, r"espp[ _-]*confirmation"),
    ):
        if re.match(prefix, safe_name, re.I):
            return folder / safe_name
    return None


def stage_file(upload: Path, inbox: Path, name: str) -> tuple[Path | None, str]:
    suffix = Path(name).suffix.lower()
    try:
        if suffix == ".pdf":
            destination = classify_pdf(upload, name)
        elif suffix == ".xlsx":
            destination = classify_workbook(upload, name)
        else:
            return None, "Only supported XLSX and PDF files can be imported."
    except Exception:
        return None, "The file is not a readable workbook or PDF."
    if destination is None:
        return None, "Could not identify a supported broker export."
    target = inbox / destination
    if target.exists():
        return None, "An export for this destination is already staged."
    if destination.parent == RSU_DIR and any(
        cmp(upload, staged, shallow=False) for staged in target.parent.glob("*.pdf")
    ):
        return None, "An identical RSU confirmation is already staged."
    target.parent.mkdir(parents=True, exist_ok=True)
    move(upload, target)
    return destination, ""


Progress = Callable[[int, int], None]


def download_step(
    step: str, inbox: Path, session: Path, progress: Progress, *, input_dir: Path | None = None
) -> int | None:
    if step == "benefit":
        download_benefit_history(inbox / ESPP_FILE, session_file=session)
        return 1
    if step == "orders":
        archive = input_dir / ORDERS_FILE if input_dir is not None else None
        if archive is not None and (
            archive.parent.is_symlink()
            or archive.is_symlink()
            or not archive.is_file()
            or archive.stat().st_size > MAX_FILE_SIZE
        ):
            archive = None
        return download_orders(
            inbox / ORDERS_FILE, session_file=session, allow_empty=True, archive=archive
        )
    if step == "rsu" and not needs_rsu_fallback(inbox):
        return None
    options = step == "options"
    paths = download_confirmations(
        benefit_type="G" if options else "RS",
        output_dir=inbox / (OPTIONS_DIR if options else RSU_DIR),
        filename_prefix="Options_Confirmation" if options else "RSU_Confirmation",
        label="options" if options else "RSU",
        session_file=session,
        interactive_relogin=False,
        checkpoint=progress,
    )
    return len(paths)
