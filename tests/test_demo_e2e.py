"""Exercise the public demo entry point, including the real browser and PDF parsers."""

import csv
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

import pdfplumber
import pytest


def _pdf_text(path: Path) -> str:
    with pdfplumber.open(path) as pdf:
        return " ".join(" ".join(page.extract_text() for page in pdf.pages).split())


@pytest.mark.e2e
def test_demo_filing(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "demo.py"
    output = tmp_path / "private-directory"
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(script), "--output-dir", str(output)],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "warning" not in result.stdout.lower()
    assert "Cash Exercise" in result.stdout and "Same-Day Sale" in result.stdout
    assert "Average cost carried into 2022: €44.3200" in result.stdout
    assert "Total cost basis: €1,551.2000" in result.stdout
    assert not (tmp_path / "input").exists()
    (run,) = output.glob("demo-*")
    bundle = run / "Steuerakt_2021"
    with (bundle / "source_data/transactions.csv").open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))

    # An earlier round trip closed the position, and a 2022 sale is outside the filing.
    assert [
        (row["date"], row["type"], Decimal(row["shares"]), Decimal(row["price_eur"]))
        for row in rows
    ] == [
        ("2020-11-27", "BUY", Decimal(20), Decimal(40)),
        ("2021-02-15", "VEST", Decimal("10.5"), Decimal(40)),
        ("2021-02-15", "SELL", Decimal("4.5"), Decimal(32)),
        ("2021-03-08", "EXERCISE", Decimal(4), Decimal(54)),
        ("2021-05-28", "BUY", Decimal(10), Decimal(44)),
        ("2021-08-16", "EXERCISE", Decimal(10), Decimal(52)),
        ("2021-08-16", "SELL", Decimal(10), Decimal(56)),
        ("2021-11-15", "SELL", Decimal(5), Decimal(54)),
    ]
    assert rows[1]["rows"] == "3,4"
    assert rows[1]["confirmation"] == "RSU_Confirmation_2021-02-16_101.pdf"
    assert rows[4]["confirmation"] == "ESPP_Confirmation_2021-05-28_102.pdf"
    assert rows[5]["citation"] == rows[6]["citation"]
    assert rows[6]["source"] == "Options_Confirmation_2021-08-16_104.pdf"

    index = bundle / "Belegverzeichnis_2021.csv"
    assert "private-directory" not in index.read_text(encoding="utf-8")
    with index.open(encoding="utf-8") as stream:
        docs = list(csv.DictReader(stream, delimiter=";"))
    assert len(docs) == 6
    assert {d["Beleg-Nr."] for d in docs} == {r["citation"].split(",")[0] for r in rows}
    assert all((bundle / "belege" / d["File in bundle"]).is_file() for d in docs)

    # Sell-to-cover loses 36. The options sale gains 116.80 and the final sale gains 48.40.
    report = _pdf_text(bundle / "00_Steuerbericht_2021.pdf")
    assert "2021 €165.20 €-36.00 €129.20 €129.20 €35.53" in report
    assert "Opening Position Derivation" in report
    assert "2020-11-27" in report and "2022-06-01" not in report
    merged = _pdf_text(bundle / "Steuerakt_2021_komplett.pdf")
    assert "private-directory" not in merged
    assert "synthetic data, not for filing" in merged
    assert "€35.53" in merged
    assert "Order Number 103" in merged and "Order Number 104" in merged
    assert "BenefitHistory.xlsx (extract)" in merged and "orders.xlsx (extract)" in merged
    with ZipFile(run / "Steuerakt_2021.zip") as archive:
        assert archive.testzip() is None
        assert {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file()} == {
            name for name in archive.namelist() if not name.endswith("/")
        }
