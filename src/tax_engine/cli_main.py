"""
Austrian Tax Engine for E-Trade RSUs and ESPP

Calculates capital gains tax using the Austrian moving average cost basis method
(Gleitender Durchschnittspreis) for stocks acquired through RSU vesting and ESPP purchases.

Main entry point for the application.
"""

import argparse
from pathlib import Path

from .evidence.confirmations import attach_confirmations, offer_confirmation_download
from .integrations.ecb_rates import RateProvider
from .loaders import (
    DEFAULT_INPUT_DIR,
    ESPP_FILE,
    OPTIONS_DIR,
    ORDERS_FILE,
    RSU_DIR,
    InputDataError,
    load_all_events,
)
from .models import ProcessedEvent
from .pipeline import (
    EXIT_ERROR,
    add_year_argument,
    print_banner,
    print_bundle_result,
    print_evidence_summary,
    run_report,
)


def main(
    argv: list[str] | None = None, *, rate_provider: RateProvider | None = None, notice: str = ""
) -> int:
    """Run the tax engine with actual data from the downloaded E-Trade files."""
    parser = argparse.ArgumentParser(description="Austrian Tax Engine for E-Trade RSUs and ESPP")
    add_year_argument(parser, example_year=2025)
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=DEFAULT_INPUT_DIR,
        help=f"Directory containing the downloaded E-Trade files (default: {DEFAULT_INPUT_DIR})",
    )
    parser.add_argument(
        "--bundle",
        dest="bundle",
        action="store_true",
        default=None,
        help="Build the submission bundle (report + every source document, "
        "numbered and merged into one PDF). On by default when --year is given.",
    )
    parser.add_argument(
        "--no-bundle",
        dest="bundle",
        action="store_false",
        help="Only print the report and write a single PDF, without the document bundle.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="Where to write the submission bundle (default: ./output)",
    )
    parser.add_argument(
        "--fetch-confirmations",
        dest="fetch_confirmations",
        action="store_true",
        default=None,
        help="When building a bundle, download the RSU release and ESPP purchase "
        "confirmation PDFs it relies on without asking (needs a valid E-Trade login).",
    )
    parser.add_argument(
        "--no-fetch-confirmations",
        dest="fetch_confirmations",
        action="store_false",
        help="Do not offer to download confirmation PDFs; the bundle cites the "
        "Benefit History workbook for transactions without one.",
    )
    parser.add_argument(
        "--no-zip",
        action="store_true",
        help="Do not create a ZIP archive of the bundle folder.",
    )
    args = parser.parse_args(argv)

    # A bundle documents one tax year, so it needs --year.
    build_the_bundle = args.bundle if args.bundle is not None else args.year is not None
    if build_the_bundle and args.year is None:
        parser.error("--bundle requires --year (a bundle documents a single tax year)")

    print_banner(args.year, extra_lines=(notice,) if notice else ())

    try:
        events = load_all_events(args.input_dir)
    except InputDataError as e:
        print(f"Error: {e}")
        return EXIT_ERROR
    if not events:
        print(f"Error: no transactions found under {args.input_dir}/")
        print("Expected at least one of:")
        expected = [
            (str(args.input_dir / ESPP_FILE), "ESPP purchases"),
            (str(args.input_dir / ORDERS_FILE), "sell orders"),
            (f"{args.input_dir / RSU_DIR}/*.pdf", "RSU confirmations (if the workbook has none)"),
            (f"{args.input_dir / OPTIONS_DIR}/*.pdf", "options confirmations"),
        ]
        width = max(len(path) for path, _ in expected)
        for path, description in expected:
            print(f"  {path:<{width}}  ({description})")
        print("\nRun `tax-download` to fetch them, or `tax-demo` to see sample output.")
        return EXIT_ERROR

    if args.year is not None:
        # Cite a confirmation PDF instead of a workbook row wherever one is on disk.
        attach_confirmations(events, args.input_dir)

    def fetch_evidence(processed: list[ProcessedEvent], year: int) -> None:
        offer_confirmation_download(processed, year, args.input_dir, fetch=args.fetch_confirmations)

    return run_report(
        events,
        year=args.year,
        pdf_prefix="tax_report",
        build_the_bundle=build_the_bundle,
        output_dir=args.output_dir,
        make_zip=not args.no_zip,
        with_evidence=args.year is not None,
        before_bundle=fetch_evidence,
        rate_provider=rate_provider,
        notice=notice,
    )


__all__ = ["main", "print_bundle_result", "print_evidence_summary"]


if __name__ == "__main__":
    raise SystemExit(main())
