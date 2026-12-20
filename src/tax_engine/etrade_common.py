"""
Shared Playwright plumbing for the E-Trade Stock Plan download scripts.

All scrapers open the same site with the same saved session, apply the same
"Custom" date filter and wait for the same loading spinner; this module holds
that logic once so selector fixes land in one place.
"""

import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Locator, Page, sync_playwright

SESSION_FILE = Path("input/etrade_session.json")
STOCKPLAN_BASE_URL = "https://us.etrade.com/etx/sp/stockplan#/myAccount/"

SPINNER_SELECTOR = ".spinner-overlay-spinner"
PAGE_LOAD_TIMEOUT_MS = 10_000
SPINNER_TIMEOUT_MS = 30_000
# How long to wait for the user to log in again after E-Trade ends the session mid-download.
RELOGIN_TIMEOUT_SECONDS = 600
# The post-login URL must stay unchanged this long before we navigate away, so an
# MFA step that briefly leaves the login URL is not interrupted.
RELOGIN_SETTLE_SECONDS = 5
MAX_RELOGINS = 10
# Pause between PDF downloads so we do not hammer E-Trade's document service.
REQUEST_DELAY_SECONDS = 5

DOWNLOAD_BUTTON_SELECTOR = '[data-test-id="Stockplanconfig.transactiontable.download"]'
BENEFIT_TYPE_SELECTOR = '[data-test-id="stockplanconf.benefittype"]'
APPLY_FILTER_SELECTOR = '[data-test-id="Filter applybtn"]'
# The filters are custom "cfc__Dropdown" widgets (a combobox button plus a
# listbox), not native <select> elements, so select_option() cannot be used.
YEAR_DROPDOWN_SELECTOR = '.cfc__Dropdown__root:has(> label:text-is("Year"))'
START_DATE_SELECTOR = 'input[name="Date Range Start"]'


class DownloadError(RuntimeError):
    """A download step did not fetch everything it was supposed to."""


class SessionError(DownloadError):
    """The saved E-Trade session is missing, invalid or expired."""


def run_download(step: Callable[[], None]) -> int:
    """Run a download step as a console command and return its exit code."""
    try:
        step()
    except Exception as e:
        print(f"Download failed: {e}")
        return 1
    return 0


@contextmanager
def stockplan_page(section: str, ready: Callable[[Page], Locator]) -> Iterator[Page]:
    """
    Open ``STOCKPLAN_BASE_URL + section`` in a visible Chromium using the saved
    session and yield the page once ``ready(page)`` is attached.

    Raises SessionError if there is no session or the site bounced us to login.
    The browser is always closed on exit.
    """
    if not SESSION_FILE.exists():
        raise SessionError(f"Session file {SESSION_FILE} not found. Please run tax-login first.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            try:
                context = browser.new_context(storage_state=str(SESSION_FILE))
            except Exception as e:
                raise SessionError(f"Error loading session: {e}. Please run tax-login.") from e

            page = context.new_page()
            url = STOCKPLAN_BASE_URL + section
            print(f"Navigating to {url}")
            page.goto(url)

            try:
                page.wait_for_url(
                    lambda u: section in u and "login" not in u, timeout=PAGE_LOAD_TIMEOUT_MS
                )
                ready(page).wait_for(timeout=PAGE_LOAD_TIMEOUT_MS)
            except Exception as e:
                raise SessionError(
                    "Login session might be expired or the page failed to load. "
                    "Please run tax-login again."
                ) from e

            yield page
        finally:
            browser.close()


def is_logged_out(page: Page) -> bool:
    """True if E-Trade bounced the page to its login screen."""
    return "login" in page.url


def wait_for_relogin(page: Page, section: str, ready: Callable[[Page], Locator]) -> None:
    """
    Block until the user has logged in again in the open browser window, then
    reopen ``section`` and save the fresh session.

    Raises SessionError if no login happens within RELOGIN_TIMEOUT_SECONDS.
    """
    print(
        "\n*** E-Trade logged the session out. Please log in again in the browser window "
        f"(waiting up to {RELOGIN_TIMEOUT_SECONDS // 60} minutes). ***"
    )
    url = STOCKPLAN_BASE_URL + section
    deadline = time.monotonic() + RELOGIN_TIMEOUT_SECONDS
    last_url = ""
    settled_since = time.monotonic()
    while time.monotonic() < deadline:
        page.wait_for_timeout(1000)
        current = page.url
        if "login" in current or current != last_url:
            last_url = current
            settled_since = time.monotonic()
            continue
        if time.monotonic() - settled_since < RELOGIN_SETTLE_SECONDS:
            continue
        try:
            page.goto(url)
            page.wait_for_url(
                lambda u: section in u and "login" not in u, timeout=PAGE_LOAD_TIMEOUT_MS
            )
            ready(page).wait_for(timeout=PAGE_LOAD_TIMEOUT_MS)
        except Exception:
            # Not really logged in yet (or bounced again): keep waiting.
            last_url = ""
            continue
        page.context.storage_state(path=str(SESSION_FILE))
        print("Login detected, resuming download.")
        return
    raise SessionError(
        f"No login within {RELOGIN_TIMEOUT_SECONDS // 60} minutes. Please run tax-login and retry."
    )


def wait_for_spinner(page: Page, timeout_ms: int = SPINNER_TIMEOUT_MS) -> None:
    """Block until every loading spinner on the page is hidden."""
    try:
        page.wait_for_function(
            "sel => Array.from(document.querySelectorAll(sel))"
            ".every(e => getComputedStyle(e).display === 'none')",
            arg=SPINNER_SELECTOR,
            timeout=timeout_ms,
        )
    except Exception:
        print(f"  WARNING: loading spinner still visible after {timeout_ms // 1000}s; continuing.")


def select_dropdown(dropdown: Locator, value: str) -> None:
    """
    Pick the option whose ``data-dropdown-option-value`` is ``value`` in an
    E-Trade ``cfc__Dropdown`` widget, given its root element.

    Raises DownloadError if the option did not become selected.
    """
    dropdown.get_by_role("combobox").click()
    option = dropdown.locator(f'[role="option"][data-dropdown-option-value="{value}"]')
    option.click()
    if option.get_attribute("aria-selected") != "true":
        raise DownloadError(f"could not select {value!r} in the filter dropdown")


def earliest_listed_year(year_dropdown: Locator) -> int:
    """
    Return the oldest year offered in an E-Trade "Year" dropdown.

    E-Trade rejects a "Custom" start date before the oldest listed year
    ("Please enter valid date"), so this is how far back a download can reach.
    """
    values = year_dropdown.locator('[role="option"]').evaluate_all(
        "els => els.map(e => e.getAttribute('data-dropdown-option-value'))"
    )
    years = [int(v) for v in values if v and v.isdigit()]
    if not years:
        raise DownloadError(f"no years found in the Year filter (options: {values})")
    return min(years)


def apply_history_filter(
    page: Page,
    *,
    year_dropdown: Locator,
    benefit_type: str | None = None,
) -> date:
    """
    Select the "Custom" year range starting January 1 of the oldest year E-Trade
    offers, apply it and return that start date.
    """
    print("Setting filters...")
    start = date(earliest_listed_year(year_dropdown), 1, 1)
    print(f"Using start date {start:%m/%d/%Y} (oldest year E-Trade offers).")
    select_dropdown(year_dropdown, "Custom")

    # The end date defaults to the end of the current year, which is what we want.
    # The start field is a masked input: type only the digits (it adds the
    # slashes itself) instead of setting the value with fill().
    start_date_input = page.locator(START_DATE_SELECTOR)
    start_date_input.click()
    start_date_input.press("ControlOrMeta+a")
    start_date_input.press("Backspace")
    start_date_input.press_sequentially(f"{start:%m%d%Y}", delay=50)
    start_date_input.press("Tab")  # leave the field so it validates

    if benefit_type is not None:
        select_dropdown(page.locator(BENEFIT_TYPE_SELECTOR), benefit_type)

    apply_button = page.locator(APPLY_FILTER_SELECTOR)
    if apply_button.is_disabled():
        messages = [m.strip() for m in page.get_by_text("valid date").all_inner_texts()]
        raise DownloadError(
            f"E-Trade rejected the start date {start:%m/%d/%Y} "
            f"(field shows {start_date_input.input_value()!r}; messages: {messages}); "
            "the Apply button stays disabled"
        )
    apply_button.click()
    wait_for_spinner(page)
    return start


def click_view_all(page: Page) -> None:
    """Expand a paginated table to show every row, if the button is present."""
    view_all_btn = page.get_by_role("button", name="View All", exact=True)
    try:
        if view_all_btn.count() == 0 or not view_all_btn.first.is_visible():
            return
        print("Clicking 'View All'...")
        view_all_btn.first.click()
        wait_for_spinner(page)
        # The page keeps polling, so "networkidle" never arrives. Wait until the
        # "Viewing X of Y" counter shows everything or the button is gone.
        page.wait_for_function(
            """() => {
                const btn = [...document.querySelectorAll('button')]
                    .find(b => b.textContent.trim() === 'View All' && b.offsetParent !== null);
                if (!btn) return true;
                const m = document.body.innerText.match(/Viewing\\s+(\\d+)\\s+of\\s+(\\d+)/);
                return m !== null && m[1] === m[2];
            }""",
            timeout=SPINNER_TIMEOUT_MS,
        )
    except Exception as e:
        print(f"  WARNING: 'View All' did not complete cleanly: {e}")


def download_confirmations(
    *,
    benefit_type: str,
    output_dir: Path,
    filename_prefix: str,
    label: str,
) -> None:
    """
    Download every confirmation PDF of ``benefit_type`` from the Stock Plan
    Confirmations page into ``output_dir``.

    Files are named ``{prefix}_{YYYY-MM-DD}_{cId}.pdf`` and skipped if already
    present, so the script is safe to re-run. Every row is attempted; if any
    fails, DownloadError is raised at the end. If E-Trade logs the session out
    part-way, the script waits for the user to log in again and resumes.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    section = "stockPlanConfirmations"

    def ready(p: Page) -> Locator:
        return p.locator(BENEFIT_TYPE_SELECTOR)

    def load_rows(page: Page) -> list[Locator]:
        apply_history_filter(
            page,
            year_dropdown=page.locator(YEAR_DROPDOWN_SELECTOR),
            benefit_type=benefit_type,
        )
        click_view_all(page)
        print(f"Scanning for {label} documents...")
        rows: list[Locator] = (
            page.locator("tr").filter(has=page.locator(DOWNLOAD_BUTTON_SELECTOR)).all()
        )
        return rows

    with stockplan_page(section, ready=ready) as page:
        rows = load_rows(page)
        print(f"Found {len(rows)} potential documents.")

        failures = 0
        relogins = 0
        i = 0
        while i < len(rows):
            try:
                if is_logged_out(page):
                    raise SessionError("session ended")
                _download_row(page, rows[i], output_dir, filename_prefix)
            except Exception as e:
                if isinstance(e, SessionError) or is_logged_out(page):
                    relogins += 1
                    if relogins > MAX_RELOGINS:
                        raise SessionError(
                            f"E-Trade ended the session {relogins} times; giving up after "
                            f"{i} of {len(rows)} {label} confirmation(s)."
                        ) from e
                    wait_for_relogin(page, section, ready)
                    total = len(rows)
                    rows = load_rows(page)
                    if len(rows) != total:
                        raise DownloadError(
                            f"{label} list changed after re-login ({total} -> {len(rows)} rows); "
                            "please run the download again."
                        ) from e
                    continue  # retry the same row
                failures += 1
                print(f"Error processing row {i}: {e}")
            i += 1

    if failures:
        raise DownloadError(
            f"{failures} of {len(rows)} {label} confirmation(s) could not be downloaded"
        )


def _download_row(page: Page, row: Locator, output_dir: Path, filename_prefix: str) -> None:
    row_text = row.inner_text()
    date_match = re.search(r"(\d{2}/\d{2}/\d{4})", row_text)
    if not date_match:
        raise DownloadError(f"no date found in row {row_text[:80]!r}")

    try:
        formatted_date = datetime.strptime(date_match.group(1), "%m/%d/%Y").strftime("%Y-%m-%d")
    except ValueError as e:
        raise DownloadError(f"unparseable date {date_match.group(1)!r}") from e

    print(f"Checking confirmation for {formatted_date}...")

    # Clicking the download icon opens the PDF in a popup; its URL carries the
    # document id (cId) we use to build a stable filename.
    with page.expect_popup() as popup_info:
        row.locator(DOWNLOAD_BUTTON_SELECTOR).click()
    popup = popup_info.value
    try:
        popup.wait_for_load_state()
        pdf_url = popup.url
        if "login" in pdf_url:
            raise SessionError("session ended")

        c_id = parse_qs(urlparse(pdf_url).query).get("cId", [""])[0]
        if not c_id:
            print(f"Could not extract cId from URL: {pdf_url}. Using timestamp fallback.")
            c_id = str(int(time.time()))

        file_path = output_dir / f"{filename_prefix}_{formatted_date}_{c_id}.pdf"
        if file_path.exists():
            print(f"File {file_path.name} already exists. Skipping.")
            return

        print(f"Downloading {file_path.name}...")
        # Fetch via the browser context so the session cookies are sent.
        response = page.context.request.get(pdf_url)
        if not response.ok:
            raise DownloadError(f"{file_path.name}: HTTP {response.status} {response.status_text}")
        file_path.write_bytes(response.body())
        print(f"Saved to {file_path}")
    finally:
        popup.close()
        time.sleep(REQUEST_DELAY_SECONDS)
