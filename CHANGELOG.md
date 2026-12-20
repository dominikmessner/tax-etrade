# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `--year 2025` calculates and reports a single tax year and builds a submission
  bundle in `output/Steuerakt_2025/`: every source document, numbered, merged into
  one PDF, plus a CSV index and a ZIP
- The report shows the opening and closing position of the year and refers to each
  transaction's source document by its number
- `--no-bundle`, `--output-dir`, `--no-zip` and `--input-dir` options; menu entry 4
  builds the bundle for a year you enter
- Stock options support, including same-day sales, and a `tax-download-options` command
- RSU releases are read from the Benefit History workbook ("Restricted Stock"
  sheet), so the calculation no longer needs a confirmation PDF per release.
  `tax-download` skips the RSU confirmations; the PDFs are used as evidence only,
  and read as data only if the workbook has no RSU sheet
- Building a bundle offers to download the RSU release and ESPP purchase
  confirmation PDFs it relies on and cites them instead of workbook rows
  (`--fetch-confirmations` / `--no-fetch-confirmations` to skip the question)

### Changed

- Sales use the execution date instead of the order date
- An ESPP file is no longer required; any combination of ESPP, RSU, options and sales works
- Commands exit with an error code when something fails, e.g. no input data, an
  expired E-Trade login, a failed download or a failed PDF export

### Fixed

- A sale with a missing price, date or quantity stops the run with a list of the
  affected rows instead of crashing or being left out of the report
- The per-sale details in the PDF show the exact average cost used for the calculation
- The E-Trade downloads work again after E-Trade's site redesign (new filter
  dropdowns, date range field and orders table). The download starts at the oldest
  year E-Trade offers, and orders already in `orders.xlsx` from before that year
  are kept
- The orders download stops with an error instead of reporting success when it
  cannot read any orders
- When E-Trade ends the session during a download ("logged in from another
  device"), the download asks you to log in again in the open browser window and
  continues where it stopped, instead of failing the remaining files or saving
  order dates as execution dates
- The orders and confirmation downloads read the list E-Trade's page loads for
  its filter instead of opening each order or document one by one: the orders
  download takes seconds, and confirmations already on disk are no longer
  requested again. Sale prices are E-Trade's exact average execution price
  instead of the table's price rounded to the cent
- Options confirmations are named after their document id. Before, each download
  saved another copy under a timestamp name, and every copy was counted as a
  separate exercise and sale. The download now warns about PDFs in the folder
  that E-Trade does not list
- `tax-login` starts from a clean browser instead of the saved session. Reusing it
  could send a flagged bot-detection cookie, after which the login page never
  finished loading. A login that times out now fails (exit code 1), so
  `tax-download` stops instead of running every step without a session

## [0.1.0] - 2026-02-05

### Added

- Initial release
- Austrian tax calculation using Moving Average Cost Basis method
- E-Trade integration for RSU and ESPP data download
- ECB exchange rate fetching for USD/EUR conversion
- PDF report generation
- RSU confirmation PDF parsing
- Interactive CLI for non-developers
