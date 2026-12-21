from ..domain.models import EventType
from .formatting import shares
from .year_report import TaxYearReport


def print_ledger(report: TaxYearReport) -> None:
    year, evidence = report.year, report.evidence
    events_to_print = report.transactions
    width = 138 if evidence else 120
    print("\n" + "=" * width)
    if year is not None:
        print(f"TRANSACTION LEDGER - {year}")
    else:
        print("TRANSACTION LEDGER")
    print("=" * width)
    header = (
        f"{'Date':<12} {'Type':<6} {'Shares':>10} {'Price USD':>12} "
        f"{'FX Rate':>10} {'Price EUR':>12} {'Total Qty':>10} "
        f"{'Avg Cost':>12} {'Gain/Loss':>12}"
    )
    if evidence:
        header += f" {'Beleg':<17}"
    print(header)
    print("-" * width)

    # Opening position makes a single-year ledger self-explanatory: the first
    # sale of the year uses an average cost that was built up in earlier years.
    if year is not None:
        opening = report.opening
        print(
            f"{'01.01.' + str(year):<12} {'OPEN':<6} "
            f"{'':>10} {'':>12} {'':>10} {'':>12} "
            f"{shares(opening.total_shares):>10} €{opening.avg_cost_eur:>11,.4f} {'':>12}"
        )

    for pe in events_to_print:
        e = pe.event
        shares_sign = "+" if e.event_type != EventType.SELL else "-"
        shares_str = f"{shares_sign}{shares(e.shares)}"
        gain_str = f"€{pe.realized_gain_loss:,.4f}" if pe.realized_gain_loss != 0 else ""

        row = (
            f"{e.event_date.isoformat():<12} {e.event_type.value:<6} "
            f"{shares_str:>10} ${e.price_usd:>11,.2f} "
            f"{e.resolved_fx_rate:>10.4f} €{e.price_eur:>11,.4f} "
            f"{shares(pe.total_shares_after):>10} €{pe.avg_cost_eur_after:>11,.4f} "
            f"{gain_str:>12}"
        )
        if evidence:
            row += f" {evidence.citation_for(pe):<17}"
        print(row)

    if year is not None:
        closing = report.closing
        print(
            f"{'31.12.' + str(year):<12} {'CLOSE':<6} "
            f"{'':>10} {'':>12} {'':>10} {'':>12} "
            f"{shares(closing.total_shares):>10} €{closing.avg_cost_eur:>11,.4f} {'':>12}"
        )

    print("=" * width)


def print_tax_summary(report: TaxYearReport) -> None:
    year = report.year
    summaries_to_print = report.summaries

    print("\n" + "=" * 80)
    if year is not None:
        print(f"YEARLY TAX SUMMARY - {year}")
    else:
        print("YEARLY TAX SUMMARY")
    print("=" * 80)
    print(
        f"{'Year':<8} {'Gains':>15} {'Losses':>15} {'Net G/L':>15} {'Taxable':>15} {'KESt Due':>15}"
    )
    print("-" * 80)

    for summary in summaries_to_print:
        print(
            f"{summary.year:<8} €{summary.total_gains:>14,.2f} "
            f"€{summary.total_losses:>14,.2f} €{summary.net_gain_loss:>14,.2f} "
            f"€{summary.taxable_gain:>14,.2f} €{summary.kest_due:>14,.2f}"
        )

    print("=" * 80)

    # FinanzOnline Kennzahlen
    print("\nFINANZONLINE (Formulars E1 / E1kv)")
    print("-" * 80)
    print("Enter the following values in FinanzOnline for each tax year:")
    print()
    for summary in summaries_to_print:
        print(f"  Year {summary.year}:")
        print(f"    Kennzahl 994 (Gains):  €{summary.total_gains:>12,.2f}")
        print(f"    Kennzahl 892 (Losses): €{summary.total_losses:>12,.2f}")
        print()
