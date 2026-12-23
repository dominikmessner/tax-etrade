# Run the local wizard from a checkout

Phase 1 is opt-in. The CLI and existing desktop launchers have not changed.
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

To open Chrome yourself, run `uv run tax-ui --no-browser` in an interactive
terminal and paste the one-time address into the browser. Do not share or
include that address in screenshots. For iterative frontend development, run
`npx vite build --watch` from `frontend/` after the initial build; refresh the wizard
after a rebuild. The Python server and built frontend share an origin; a
standalone Vite dev server does not have access to the authenticated API.

**Use existing files** checks the usual `input/` layout, or pass
`--input-dir /path/to/input`. The wizard lists recognized and ignored files
before calculating. Real previews may contact the ECB for missing rates.
They do not contact E-Trade. Temporary copies are removed after preview;
no wizard PDFs or ZIPs are saved in this phase.

Frontend checks: `npm --prefix frontend test` and
`npm --prefix frontend run build`.
