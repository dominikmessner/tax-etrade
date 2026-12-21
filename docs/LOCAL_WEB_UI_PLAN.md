# Local tax filing wizard

Status: proposed. This plan covers a local browser interface for one Austrian
tax year and one security per run. The existing CLI remains available, including
its all-years mode.

## What a successful run looks like

After initial setup, a user double-clicks the macOS or Windows launcher, picks
a year, and imports their E-Trade records. Before filing, they can answer:

- Did the engine include the right transactions and opening position?
- Which amounts do I enter in FinanzOnline, and where?
- Can I trace a gain or loss back to the source documents?
- What should I keep in case the Finanzamt asks for evidence?

The wizard prepares the figures and documents. It does not submit a return,
calculate the user's entire tax liability, or combine multiple securities.
There is no hosted service, user account, database, or telemetry.

## User journey

### 1. Choose a tax year

Open the wizard directly in the default browser. Suggest the last completed
calendar year and let the user change it. Show the selected year throughout.
Offer **Start**, **Use existing files**, and **Try the demo**.

Explain what stays on disk and when the app contacts E-Trade or the ECB.
Don't promise that the whole application works offline. The demo should work
offline after installation, use synthetic files and fixed rates, and never
read the user's input directory or brokerage session. Label the demo on every
screen and in exports. Give it a separate working and output directory.

### 2. Import records

**E-Trade.** Explain which records the app will request. On explicit user
action, launch the existing visible Chromium login window. The user checks the
E-Trade address and enters credentials and MFA there. The wizard displays
“Waiting for you to sign in” and continues automatically when the integration
confirms success. Closing the window early must offer retry or manual import.

Do not embed the login in an iframe or collect credentials in the wizard.
Embedding depends on the broker's framing and cookie policies and makes it
harder to verify the login address. Keep the existing warning about automated
access and E-Trade's terms visible before sign-in.

If a saved session exists, offer to use it or sign in again. File presence
alone does not establish that the session is valid. On expiry, pause the
affected step, ask the user to sign in again, and retry without duplicating
transactions. Offer **Forget saved session** with confirmation. Explain that
removing the local file does not revoke a session at E-Trade.

**Existing files.** Let users review recognized files under `input/` or select
supported workbooks and PDFs manually. Explain which exports are needed for
their transaction types and how to obtain them. Stage selected files separately;
never silently merge them with unrelated previous imports. Do not import
session files. Show which files were ignored and why.

**Progress.** List Benefit History, sell orders, option exercise confirmations,
and any required fallback downloads. Reuse the downloader's decisions about
which records are needed. Show real counts when known, otherwise show the
current operation. Distinguish skipped, completed, and failed steps. Preserve
completed work on retry and offer cancel at safe points.

### 3. Review the data

Show the security, date range, transaction counts by type, and the opening
share count and average cost. Expand each group into dated rows with quantities,
values, and source references. Separate earlier acquisitions from activity in
the selected year. Explain that earlier purchases and vestings can affect the
cost of shares sold this year without being taxed again.

Computing the opening position requires the engine. Run the calculation as a
preview after import, including FX resolution. Review confirms that preview
before preparing the filing documents. Changing the year or inputs invalidates
the preview and any associated download links.

Distinguish errors that prevent calculation from evidence warnings:

| Situation | What the user can do |
| --- | --- |
| No events for this year | Choose a year with data or import more records. |
| Conflicting symbols | Separate the securities and start again. Ask the user to verify files without a symbol. |
| Sale exceeds the recorded holding | Inspect the affected sale and add missing history. |
| A required exchange rate is unavailable | Show the date and retry rate resolution. |
| Optional RSU or ESPP confirmation is missing | Fetch it or keep the workbook citation. |
| A cited document is unavailable | Identify the affected rows and flag the evidence gap in the export summary. |

Do not label a run complete merely because the engine could parse the supplied
files. Ask the user to check coverage against their broker records.

### 4. Explain the result

Lead with the values the user needs for E1kv. Use the German field names and
Kennzahlen alongside short explanations. The following amounts are illustrative:

```text
FinanzOnline / E1kv                              Tax year 2025

994   Einkünfte aus Kapitalvermögen         12.450,32   [Copy]
892   Verluste aus Kapitalvermögen            -820,15   [Copy]

      Net capital gains                    11.630,17

      [Show the sales behind these amounts]
```

Validate field labels, sign rules,
and accepted input format against the applicable year's form before release.
Copy only the field value, without a currency symbol or thousands separators.
Preserve the negative sign for losses. Offer selectable text if clipboard
access fails. Keep any engine-provided tax estimate separate from filing
values and explain its assumptions. Never present it as a final amount due.

Let the user expand a total into sales, then inspect one sale's proceeds,
exchange rate, quantity, moving average cost immediately before the sale,
and realized result. Link to the acquisitions behind the average and to the
source file, sheet, row, or Beleg-Nr. where available. Explain why broker
figures can differ from the Austrian EUR calculation. Base explanations on
the [calculation method](TAX_CALCULATION_METHOD.md) and values supplied by
the engine, not a second implementation of the formulas in JavaScript.

### 5. Prepare and save documents

Offer the standalone tax report PDF, merged evidence PDF, and complete ZIP.
Before numbering the bundle, list missing confirmations for the RSU releases
and ESPP purchases the report actually relies on. Ask before contacting
E-Trade. If the user declines or a match fails, retain the workbook reference
where available. A matching PDF improves the citation, not the calculation.

Show the output location, distinguish primary from supporting evidence, and
explain what the ZIP contains. Include the existing transaction CSV with its
original source references. Reflect final evidence numbers in the wizard.
If one export fails, keep the reviewed figures and successful files available,
show what is missing, and let the user retry. Preserve past runs in separate
output directories.

## Interface design

Use a compact step indicator: Year, Import, Review, Results. Keep exports on
the results page. Back navigation should retain valid work. Explain what will
be discarded before a change requires re-importing data.

Use a single reading column for guidance and wider tables for transactions.
Align monetary values by decimal place, use tabular numerals, and keep signs
visible. On narrow screens, expand rows into labelled details. Support keyboard
navigation, visible focus, screen-reader progress updates, and reduced motion.
Never rely on color alone to indicate a warning. Bundle all fonts and assets.

## Implementation

### Share the Python workflow

`src/tax_engine/pipeline.py` currently combines calculation, console output,
file generation, and exit codes in `run_report`. Extract the reusable stages
behind that function rather than invoking CLI commands or parsing stdout.

1. Load and validate a run's inputs using the existing ingestion code.
2. Apply the year cutoff before resolving FX rates. Keep earlier history.
   Call `calculate` once and retain the processed events and summaries.
3. Build the preview with `build_year_report`. Expose structured warnings and
   source references. If a detail needed for an explanation is missing, add
   it to the shared report model and test it there.
4. Turn the `before_bundle` interaction into an explicit confirmation choice.
   Resolve evidence, rebuild the final report with its evidence index, and
   call the existing PDF and bundle writers.
5. Keep CLI prompts, console rendering, flags, and exit codes in the CLI
   adapter. Use the same services for the browser and the offline demo.

Make E-Trade operations accept explicit working paths and progress callbacks
where they currently rely on fixed paths or terminal interaction. Keep
Playwright objects on their owning worker. Do not change broker login mechanics,
tax rules, rounding, or evidence matching as part of the UI work.

### Local server and client

Add a `tax-ui` Python entry point using FastAPI and Uvicorn. Serve a compiled
React, TypeScript, Vite, and Tailwind client from the same origin. Keep client
sources in `frontend/` and the Python adapter in `src/tax_engine/web/`.
Use a single local process with one active run at a time. A worker performs
blocking downloads, calculations, and PDF generation away from the HTTP loop.

Proposed API, relative to `/api`:

| Request | Purpose |
| --- | --- |
| `POST /runs` | Start a run with a year and source: demo, existing files, manual selection, or E-Trade. |
| `POST /runs/{id}/files` | Stage and validate selected files. |
| `POST /runs/{id}/actions` | Start login, import, prepare exports, retry, or cancel. Include the confirmation choice when needed. |
| `GET /runs/{id}` | Return current state, safe progress details, warnings, and available actions. |
| `GET /runs/{id}/events` | Stream progress using Server-Sent Events (SSE). |
| `GET /runs/{id}/report` | Return filing values, ledger details, and evidence references. |
| `GET /runs/{id}/artifacts/{key}` | Retrieve a specific generated file or approved evidence document. |
| `DELETE /session/etrade` | Forget the local brokerage session after confirmation. |

Keep the server authoritative about valid transitions. Reject duplicate starts
and conflicting actions. A refresh or SSE reconnect reads the current snapshot
instead of restarting a job. Keep run state in memory; recovery after process
exit uses saved files, not a persisted job queue. Serialize monetary amounts
and rates as decimal strings. Return stable error codes with actionable
messages, never raw tracebacks.

### Privacy and lifecycle

- Bind only to `127.0.0.1` on an available port. Validate Host and Origin,
  disable cross-origin access, and require a per-launch authorization secret.
  Exchange a one-time browser bootstrap token for a short-lived HttpOnly,
  SameSite cookie. Protect state changes against CSRF and authorize SSE and
  downloads too. Keep secrets out of logs and URL query strings.
- Serve only packaged assets and explicitly registered artifacts for the
  current run. Never serve the project root, `input/`, or arbitrary paths.
  Restrict file types and sizes, reject path traversal and symlink escapes,
  and isolate temporary files. Never expose `etrade_session.json`.
- Disable caching of financial responses. Keep financial data out of browser
  storage, analytics, and routine logs. Do not load third-party scripts.
- Provide a quit action and an idle shutdown policy that does not interrupt
  active work. Close worker-owned browsers and clean up temporary copies on
  exit. Preserve original inputs, saved exports, and deliberately saved sessions.

### Packaging and rollout

Build the client in development and release CI. Include the compiled assets
in Python package data and the downloadable source distribution used by the
launchers. Test the installed wheel and the extracted release archive on a
machine without Node.js. Document how contributors build or refresh assets
from a raw checkout.

Keep `tax-ui` opt-in until the wizard passes the release checks. Then change
`run_tax_engine.command` and `run_tax_engine.bat` to start it after setup.
Avoid reinstalling dependencies on every launch when nothing changed. Retain
the existing menu as a fallback, including all-years calculation. If browser
launch fails, offer a safe manual opening path. Document first-run Python and
Chromium requirements, local data locations, session removal, and CLI usage
in the README. A standalone native installer is a separate project.

## Delivery milestones

Estimates are engineering days for one developer, assuming the existing
downloader can report progress without a major rewrite. Reassess after the
first working run and the E-Trade integration.

| Phase | Estimate | Exit criterion |
| --- | --- | --- |
| 1. Local demo and existing files | 1-2 days | `tax-ui` opens a wizard, calculates one year, and shows the same figures as the CLI without a broker login. |
| 2. Guided import | 1-2 days | Manual file selection and interactive E-Trade import reach review, with progress, cancellation, and retry. |
| 3. Filing and evidence | 2-3 days | Users can trace totals, copy field values, choose confirmations, and save the PDF and bundle. |
| 4. Release | 2-3 days | Packaged launchers work on both platforms, failure paths are tested, and the README explains setup and recovery. |

## Verification checklist

- [ ] Extend `tests/test_pipeline.py` to verify CLI and UI parity for opening
      positions, year cutoffs, gains, losses, precision, and evidence choices.
- [ ] Use the synthetic broker files from `tests/test_demo_e2e.py` in a browser
      test through to PDF and ZIP. Check the CSV and Beleg numbers against the
      on-screen transaction details. Run without network access or real inputs.
- [ ] Test missing history, mixed symbols, empty years, unavailable rates,
      mismatched confirmations, and partially failed exports.
- [ ] Simulate successful login, cancellation, expiry, and retry without live
      credentials in CI. Check refresh during import and repeated button clicks.
- [ ] Verify unauthorized requests cannot read results or start jobs. Check
      artifact isolation, session-file exclusion, and cleanup after shutdown.
- [ ] Check copy formatting against the relevant FinanzOnline fields and verify
      keyboard-only navigation, narrow layouts, and accessible error messages.
- [ ] Run the existing Python test, lint, and type checks plus frontend tests,
      type checks, and a production build. Smoke-test clean installs, repeat
      launches, browser fallback, and the CLI menu on macOS and Windows.
- [ ] Before switching the default launcher, manually verify the separate
      E-Trade login and MFA flow with an authorized account. Keep account data
      and screenshots out of the repository.
