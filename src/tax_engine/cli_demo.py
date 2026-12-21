"""Exercise the filing CLI with synthetic broker files and fixed exchange rates."""

import argparse
from pathlib import Path
from tempfile import mkdtemp

from .cli_main import main as file_report
from .demo_inputs import NOTICE, create_demo_inputs, demo_rates


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, choices=(2020, 2021, 2022), default=2021)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output/demo"),
        help="Parent for a fresh demo run (default: output/demo)",
    )
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    run = Path(mkdtemp(prefix="demo-", dir=args.output_dir))
    inputs = run / "input"
    print(f"Generating synthetic broker files in {inputs}")
    create_demo_inputs(inputs)
    return file_report(
        [
            "--input-dir",
            str(inputs),
            "--year",
            str(args.year),
            "--output-dir",
            str(run),
            "--no-fetch-confirmations",
        ],
        rate_provider=demo_rates,
        notice=NOTICE,
    )


if __name__ == "__main__":
    raise SystemExit(main())
