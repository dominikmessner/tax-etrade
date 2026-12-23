# Austrian Tax Engine for E-Trade RSUs and ESPP

Calculates capital gains tax using the Austrian moving average cost basis method (Gleitender Durchschnittspreis) for stocks acquired through RSU vesting and ESPP purchases.

> ⚠️ **DISCLAIMER**: This software is provided "as is", without warranty of any kind. **Use at your own risk.** The calculations are based on my understanding of Austrian tax law and may contain errors. This tool is not a substitute for professional tax advice. Always verify the results with a qualified tax advisor (Steuerberater) before filing your tax return. The author(s) assume no liability for any financial losses, penalties, or other damages arising from the use of this software.

## Local tax filing wizard (opt-in)

The browser wizard guides you through one Austrian tax year for one security. It runs
on your computer, does not file a return, and can prepare the report and supporting
evidence as PDFs, CSV and ZIP. **Try the demo** uses synthetic 2021 records and works
offline after installation; real runs default to the last completed year.

- Download and extract the bundled `tax_engine-*.tar.gz` distribution (built by CI
  under **Actions → CI → tax-engine-distributions**). Use this archive, not GitHub's
  automatically generated **Download ZIP**, for the prebuilt wizard.
- Install Python 3.10 or newer and make it available in your terminal. On first run,
  the launchers set up `.venv` and download dependencies and Playwright Chromium.
  Chromium is required for demo records, reports and E-Trade login; on Linux,
  install the browser's system dependencies if Playwright reports they are missing.
- From the extracted folder, on macOS or Linux run
  `./run_tax_engine.command --wizard`; on Windows Command Prompt run
  `run_tax_engine.bat --wizard`. Without `--wizard`, both launchers still open the
  CLI menu, including all-years calculation. If your browser does not open, copy the
  one-time address displayed in the terminal or add `--no-browser` after `--wizard`.
  Keep that address private.
- Alternatively, install the bundled wheel in a virtual environment with
  `python -m pip install <wheel-file>`, then run `playwright install chromium` and
  `tax-ui` from the folder where you keep your tax data. Node.js is not needed for
  either packaged distribution.

The wizard reads existing records from `input/`. Manual imports and wizard downloads
are staged temporarily; exports are saved to timestamped folders in `output/filings/`
(demo: `output/demo/`). Keep these files private. To remove saved brokerage sign-in
data, use **Forget saved E-Trade session** or delete `input/etrade_session.json`.
Use **Quit** to stop the local server. The command-line tools are still available:
`tax-engine` calculates all years; `tax-engine --year 2025` creates a single-year bundle.

For a raw checkout, build or refresh the wizard with Node.js 24:
`npm --prefix frontend ci` followed by `npm --prefix frontend run build`.
See the [wizard development guide](docs/LOCAL_WEB_UI_DEVELOPMENT.md) for tests.

## Easy Start (Mac Users)

If you are not a developer, you can simply use the provided script:

1.  **Download the entire project** as a ZIP from GitHub (click "Code" → "Download ZIP") and extract it.
2.  Double-click the `run_tax_engine.command` file inside the extracted folder.
3.  With Python already installed, it sets up the environment, installs dependencies, and opens a menu.
4.  Follow the menu options to Login, Download Data, and Calculate Tax.

*Note: The first time you run it, you might need to right-click and select "Open" if macOS warns about an unidentified developer, or allow it in System Settings.*

## Easy Start (Windows Users)

If you are not a developer, you can simply use the provided script:

1.  **Download the entire project** as a ZIP from GitHub (click "Code" → "Download ZIP") and extract it.
2.  Double-click the `run_tax_engine.bat` file inside the extracted folder.
3.  With Python already installed, it sets up the environment, installs dependencies, and opens a menu.
4.  Follow the menu options to Login, Download Data, and Calculate Tax.

## Easy Start (Linux Users)

If you are not a developer, you can use the same script as Mac users:

1.  **Download the entire project** as a ZIP from GitHub (click "Code" → "Download ZIP") and extract it.
2.  Open a terminal in the extracted folder and run:
    ```bash
    chmod +x run_tax_engine.command
    ./run_tax_engine.command
    ```
3.  With Python already installed, it sets up the environment, installs dependencies, and opens a menu.
4.  Follow the menu options to Login, Download Data, and Calculate Tax.

## Easy Start (Devcontainer)

In Visual Studio Code, open this workspace using the Dev Containers extension to run it inside the provided development container.

The container includes a lightweight desktop (fluxbox) and a Chromium browser installed via Playwright (will be installed after creating the container).

Security note: The container runs with elevated privileges so Playwright's Chromium can run correctly. This isolates the container's browser from your host browser but is not a hardened sandbox - do not rely on it as an unescapable security boundary for untrusted code.

Access the desktop:
- Open in a browser at http://localhost:6080
- Or connect with a VNC client on port 5901 (port may vary; check the VS Code "Ports" tab)

Start the download assistant (it opens the browser inside the container):
```bash
uv run tax-download
```

Use the assistant to log in to E-Trade and download the required files (Benefit History, Orders, options confirmations).

## Developer Quick Start

### 1. Setup environment

```bash
brew install uv
uv sync --all-extras
uv run pre-commit install
```

### 2. Run the offline demo

Install Chromium once, then run the demo:

```bash
uv run playwright install chromium
uv run demo.py
```

`tax-demo` creates synthetic Excel workbooks and confirmation PDFs under
`output/demo/demo-*/input/`. It runs the same parsers and filing command as
`tax-engine`, with fixed exchange rates and no downloads. It never reads your
`input/` directory. Each run gets a new folder with the report, merged PDF and ZIP.

The default year (2021) covers fractional RSU vesting, sell-to-cover, ESPP,
a cash exercise, a same-day options sale and a manual sale. Expect €165.20 in
gains, €36.00 in losses, €35.53 KESt and 35 shares carried into 2022. Try
`uv run tax-demo --year 2022` to see the position close at a loss.

Run the same end-to-end check as CI with `uv run pytest -m e2e`. It checks
the ledger, document citations, PDF contents and ZIP. To run the other tests
without Chromium, use `uv run pytest -m "not e2e"`.

### 3. Fetch Your Data
To automate downloading transaction history from E-Trade:

1.  **Install Playwright browsers** (first time only):
    ```bash
    uv run playwright install chromium
    ```

2.  **Run the download assistant**:
    ```bash
    uv run tax-download
    ```
    This will guide you through login and automatically download all required files: the Benefit History workbook (ESPP purchases and RSU releases), the sell orders and any options exercise confirmations. RSU release and ESPP purchase confirmation PDFs are not needed for the calculation; building a bundle offers to download the ones it cites (see [Filing a Single Tax Year](#filing-a-single-tax-year)).

    Alternatively, you can run individual tasks:
    ```bash
    uv run tax-login
    uv run tax-download-espp
    uv run tax-download-orders
    uv run tax-download-rsu        # every RSU release confirmation (optional)
    uv run tax-download-options
    ```

    The downloads land in `input/`:

    | Path | Contents | Required |
    |------|----------|----------|
    | `input/espp/BenefitHistory.xlsx` | ESPP purchases and RSU releases | if you have ESPP or RSUs |
    | `input/orders/orders.xlsx` | Sell orders | only if you sold shares |
    | `input/options/*.pdf` | Options exercise confirmations | only if you have options |
    | `input/rsu/*.pdf` | RSU release confirmations | no: evidence for the bundle; read as data only if the workbook has no "Restricted Stock" sheet |
    | `input/espp/confirmations/*.pdf` | ESPP purchase confirmations | no: evidence for the bundle |
    | `input/etrade_session.json` | Your logged-in E-Trade session (cookies) | created by `tax-login` |

    Any combination works; the engine simply skips sources that are not present.

### 4. Run Analysis
Once your data is in the `input/` directory:

```bash
uv run main.py                     # all years
uv run main.py --year 2025         # one tax year
uv run main.py --input-dir ~/data  # data somewhere else
```

It will print the ledger and yearly summary and write `tax_report_*.pdf`. The command exits with a non-zero status if no transactions were found, the requested year has no data, or the PDF could not be written.

## Filing a Single Tax Year

To file one year, pass `--year`:

```bash
uv run main.py --year 2025
```

This calculates the opening position from prior years, reports only 2025 and builds a **submission
bundle** in `output/Steuerakt_2025/`:

```
output/Steuerakt_2025/
├── Steuerakt_2025_komplett.pdf   ← the single file to submit
├── 00_Steuerbericht_2025.pdf     ← the tax report on its own
├── Belegverzeichnis_2025.csv     ← document index as CSV
├── README.txt                    ← what is in the bundle and why
├── belege/                       ← every source document, named by Beleg-Nr.
│   ├── B-001_RSU_Confirmation_<date>_<id>.pdf
│   ├── …
│   ├── B-034_BenefitHistory_extract.pdf
│   └── B-035_orders_extract.pdf
└── source_data/                  ← original workbooks and transactions.csv
```

`Steuerakt_2025_komplett.pdf` contains a cover page, the tax report, and then every
document behind a cover sheet carrying its Beleg-Nr. Each row of the transaction
ledger in the report cites that number, so the Finanzamt can follow any figure back
to its document. A ZIP of the folder is written next to it.

RSU releases and ESPP purchases come from the Benefit History workbook. For each,
E-Trade also has a confirmation PDF, which is stronger evidence than a row of the
workbook. After the calculation, the bundle step lists the releases and purchases
it relies on that have no PDF in `input/` yet and asks whether to download them
(this needs a valid E-Trade login). A PDF is cited only if it shows the same date,
share count and market value as the workbook; transactions without one cite their
workbook rows. `source_data/transactions.csv` records the exact USD to EUR rate,
original file, sheet and row numbers for each transaction, including those behind
the opening position. A matching PDF changes the citation, not the original source.

Useful flags:

| Flag | Effect |
|------|--------|
| `--year 2025` | Limit the calculation and report to tax year 2025 |
| `--no-bundle` | Just print the report and write a single PDF |
| `--output-dir DIR` | Write the bundle somewhere other than `./output` |
| `--no-zip` | Skip the ZIP archive |
| `--fetch-confirmations` | Download the confirmation PDFs the bundle cites without asking |
| `--no-fetch-confirmations` | Never offer the download; cite workbook rows where no PDF is on disk |

### Why documents from earlier years are in the bundle

Austria requires the moving average cost basis, so the gain on a 2025 sale is the
sale price minus the average cost of the *whole* holding — which earlier vests and
purchases built up. The bundle therefore separates:

- **Primary** documents: the transactions of the filed year.
- **Supporting** documents: the earlier acquisitions that establish the average cost
  carried into 1 January of that year. They are not taxed in the report; they are
  there to substantiate the opening figure. They reach back only to the last date
  the depot was empty, because the average cost resets at that point.

Appendix A of the report reproduces those earlier transactions so the opening
average cost can be recomputed line by line.

## Filing in FinanzOnline

The tax report output includes the values you need for your Austrian tax return (Formulars E1 / E1kv):

| Kennzahl | Description | Value to enter |
|----------|-------------|----------------|
| **994**  | Realized gains from capital assets (Einkünfte aus Kapitalvermögen) | Total gains for the year |
| **892**  | Realized losses from capital assets (Verluste aus Kapitalvermögen) | Total losses for the year (as a negative number) |

These Kennzahlen are shown in both the console output and the generated PDF report.

## About the E-Trade login

`tax-login` opens a real, visible Chromium window for you to sign in (including MFA); the tool never sees your password. Be aware of two things:

- The browser is launched with settings that make it present as an ordinary desktop Chrome (for example hiding the `navigator.webdriver` flag), because E-Trade otherwise refuses to load the login page in an automated browser. Automated access may be restricted by E-Trade's terms of use; you are responsible for deciding whether to use it.
- The session is stored in `input/etrade_session.json`. That file grants access to your brokerage account for as long as the session is valid. It is excluded from git by `.gitignore`; do not copy it anywhere else and delete it when you are done.

## How It Works

The calculator handles one security per run. It rejects conflicting ticker symbols
when the files provide them. Check files without symbols before combining them.

For library use, resolve exchange rates before calculation:

```python
from tax_engine import calculate, load_all_events, resolve_fx_rates
from tax_engine.reporting import build_year_report

events = load_all_events()
priced = resolve_fx_rates([e for e in events if e.event_date.year <= 2025])
report = build_year_report(calculate(priced), 2025, with_evidence=True)
```

`resolve_fx_rates` returns copies and fetches missing rates in one batch. You can
skip it if every event already has an `fx_rate`. An unpriced event now raises
`InputDataError` during calculation instead of making a network request.

For a detailed explanation of the tax calculation methodology, including the moving average cost basis formula, currency conversion, and practical examples, see the [Tax Calculation Method](docs/TAX_CALCULATION_METHOD.md) documentation.
