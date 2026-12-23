# Run the local wizard from a checkout

The wizard is opt-in. The CLI and existing desktop launchers have not changed.
From the repository root, with Python 3.12, uv, and Node 20.19+ or 22.12+:

```sh
uv sync --all-extras
uv run playwright install chromium
npm --prefix frontend ci
npm --prefix frontend run build
uv run tax-ui
```

The Python process serves the build and opens the default browser on a random
loopback port. Choose **Try the demo → Calculate preview → Confirm review** to
see the 2021 result. You should see gains of EUR 165.20, losses of EUR −36.00,
and a net gain of EUR 129.20. The demo works offline after installation and
does not look at the real input directory or any brokerage session.
Use **Prepare exports** to write a standalone PDF, merged evidence PDF,
transaction CSV and ZIP into a new timestamped folder under `output/demo/`.

To open Chrome yourself, run `uv run tax-ui --no-browser` in an interactive
terminal and paste the one-time address into the browser. Do not share or
include that address in screenshots. For iterative frontend development, run
`npx vite build --watch` from `frontend/` after the initial build; refresh the wizard
after a rebuild. The Python server and built frontend share an origin; a
standalone Vite dev server does not have access to the authenticated API.

**Use existing files** checks the usual `input/` layout, or pass
`--input-dir /path/to/input`. The wizard lists recognized and ignored files
before calculating. Real previews may contact the ECB for missing rates.
They do not contact E-Trade unless you explicitly request missing confirmation
PDFs. Temporary copies are removed at the end of the run.
For **Select files manually**, download Benefit History using **Download
Expanded**, export sell orders, and download applicable option exercise
confirmations. Select the XLSX/PDF files together; do not include a brokerage
session file. Staged imports are discarded when you start a new run or quit.

**Start with E-Trade** opens a separate visible Chromium window after you
choose to sign in. Verify the broker's address in that window. A saved
session may have expired; the wizard can pause for another sign-in. Signing in
to a different E-Trade account discards this run's staged downloads and
restarts the import. As with the CLI, keep only the signed-in account's
`orders/orders.xlsx` in the configured input directory: the wizard automatically
preserves orders older than E-Trade's download window from that local workbook
and does not change the workbook.
**Forget saved session** removes only the local session file, not the
broker's session. Automated access may be restricted by E-Trade's terms.

Frontend checks: `npm --prefix frontend test` and
`npm --prefix frontend run build`. Vite writes the production client to
`src/tax_engine/web/dist/`; rebuild after changing frontend sources.
Run `uv build` after the frontend build to produce the wheel and downloadable
source archive (including both desktop launchers) in `dist/`.

After the client build and Chromium installation, run the browser test and
optionally capture the synthetic demo:

```sh
TAX_WIZARD_SCREENSHOTS="$HOME/screenshots" uv run pytest tests/test_wizard_e2e.py -m e2e
```
