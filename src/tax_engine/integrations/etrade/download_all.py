"""
Run the complete E-Trade download sequence: login, then every data source the
tax calculation reads.

RSU release and ESPP purchase confirmation PDFs are not part of it: the
calculation reads those transactions from the Benefit History workbook, and
building a bundle offers to fetch the PDFs it cites (``tax-download-rsu``
still downloads all RSU confirmations). The one exception: if the workbook
has no "Restricted Stock" sheet, the calculation reads RSU releases from the
PDFs, so they are downloaded too.

Each download step is independent; a failure in one is reported and the
remaining steps still run.
"""

import sys
from collections.abc import Callable
from pathlib import Path

from ...loaders import DEFAULT_INPUT_DIR, ESPP_FILE, has_rsu_sheet
from .download_espp import download_benefit_history
from .download_options import download_options_confirmations
from .download_orders import download_orders
from .download_rsu import download_rsu_confirmations
from .login import login


def needs_rsu_fallback(input_dir: Path) -> bool:
    return not has_rsu_sheet(input_dir / ESPP_FILE)


def download_rsu_if_not_in_workbook() -> None:
    """Fetch the RSU confirmations if the Benefit History cannot supply the releases."""
    if not needs_rsu_fallback(DEFAULT_INPUT_DIR):
        print("RSU releases are in the Benefit History workbook; PDFs not needed.")
        return
    print("The Benefit History has no Restricted Stock sheet; downloading RSU confirmations.")
    download_rsu_confirmations()


DOWNLOAD_STEPS: list[tuple[str, Callable[[], object]]] = [
    ("Download ESPP History", download_benefit_history),
    ("Download RSU Confirmations (if needed)", download_rsu_if_not_in_workbook),
    ("Download Orders History", download_orders),
    ("Download Options Confirmations", download_options_confirmations),
]


def main() -> int:
    print("Starting full download process...")

    print("\n=== Step 1: Login ===")
    try:
        login()
    except Exception as e:
        print(f"Login failed: {e}")
        return 1

    failures = 0
    for number, (title, step) in enumerate(DOWNLOAD_STEPS, start=2):
        print(f"\n=== Step {number}: {title} ===")
        try:
            step()
        except Exception as e:
            failures += 1
            print(f"{title} failed: {e}")

    if failures:
        print(f"\nCompleted with {failures} failed step(s). See the messages above.")
        return 1
    print("\nAll tasks completed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
