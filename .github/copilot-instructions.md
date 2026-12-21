# Copilot Instructions for Tax Engine

## Project Overview

This is an **Austrian Tax Engine** that calculates capital gains tax using the **Moving Average Cost Basis method** (Gleitender Durchschnittspreis) required by Austrian tax law. It processes stock transactions from E-Trade (RSU vesting, ESPP purchases, and sales).

## Running Commands

- **Always use `uv run`** to execute Python commands (not `pip`, `python`, or `python3`)
- Run tests: `uv run pytest tests/ -v`
- Run the app: `uv run python main.py`

## Architecture Notes

- **domain/**: Models, Austrian tax rules and moving average calculation. No I/O or third-party imports.
- **integrations/**: ECB exchange rates and E-Trade downloads.
- **loaders.py** and **ingestion/**: Turn downloaded Excel and PDF files into `StockEvent`s.
- **evidence/**: Match confirmations and number supporting documents.
- **pipeline.py**: Resolve rates, calculate and prepare a report for either CLI.
- **reporting/**: Console, HTML, PDF and bundle output share one `TaxYearReport`.
- **tax_engine.py**: Compatibility methods for `TaxEngine` callers.
- **sample_data.py**: Creates sample events for testing/demo

## Conventions

- All money and share amounts are `Decimal`; use the separate precisions in `domain/tax_rules.py`.
- Tests must not touch the network. Supply explicit rates or pass a test provider to `resolve_fx_rates`.
- CLI `main()` functions return an exit code

## Key Tax Rules (Austrian Law)

- **Rule A**: Moving average recalculated on every acquisition (VEST/BUY)
- **Rule B**: Selling doesn't change the average cost, only reduces quantity
- **Rule C**: Cannot sell more shares than currently held (depot check)
- **KESt Rate**: 27.5% on capital gains
- Losses can offset gains within the same year but cannot be carried forward
