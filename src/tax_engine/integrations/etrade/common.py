"""
Shared Playwright plumbing for the E-Trade Stock Plan download scripts.

All scrapers open the same site with the same saved session, apply the same
"Custom" date filter and wait for the same loading spinner; this module holds
that logic once so selector fixes land in one place.

The data itself is not read from the rendered tables: applying the filter
makes the page fetch its rows as JSON (``/webapisp/stockplan/ah/...``), and we
read that response. It carries every row, with no pagination, plus the details
(execution dates, document ids) the tables only show one row at a time.
Calling those endpoints ourselves would need the page's per-session ``stk1``
header, so we let the page make the request and capture its response.
"""

import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, NamedTuple

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, Request, Response, sync_playwright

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
PDF_ATTEMPTS = 3

ETRADE_ORIGIN = "https://us.etrade.com"
CONFIRMATIONS_API = "/webapisp/stockplan/ah/confirmations.json"
CONFIRMATIONS_SECTION = "stockPlanConfirmations"
PDF_API = "/webapisp/stockplan/pdf/"
# The PDF endpoint and the name of its id parameter for each benefit type, as the
# confirmations page builds the link: release confirmations take a ``cId``,
# exercise confirmations a ``tId``.
CONFIRMATION_PDFS = {
    "RS": ("getReleaseConfirmation.pdf", "cId"),
    "G": ("getExerciseConfirmation.pdf", "tId"),
    "P": ("getEsppConfirmation.pdf", "cId"),
}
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


class ConfirmationBrowserClosed(SessionError):
    """The confirmation browser was closed during a download."""


class DownloadCancelled(Exception):
    pass


def run_download(step: Callable[[], object]) -> int:
    """Run a download step as a console command and return its exit code."""
    try:
        step()
    except Exception as e:
        print(f"Download failed: {e}")
        return 1
    return 0


@contextmanager
def stockplan_page(
    section: str, ready: Callable[[Page], Locator], *, session_file: Path | None = None
) -> Iterator[Page]:
    """
    Open ``STOCKPLAN_BASE_URL + section`` in a visible Chromium using the saved
    session and yield the page once ``ready(page)`` is attached.

    Raises SessionError if there is no session or the site bounced us to login.
    The browser is always closed on exit.
    """
    session_file = session_file or SESSION_FILE
    if not session_file.exists():
        raise SessionError(f"Session file {session_file} not found. Please run tax-login first.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            try:
                context = browser.new_context(storage_state=str(session_file))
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

            try:
                yield page
            except Exception as exc:
                if not page.is_closed() and is_logged_out(page):
                    raise SessionError("E-Trade session ended.") from exc
                raise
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
    if not wait_for_login(page, section, ready, RELOGIN_TIMEOUT_SECONDS):
        raise SessionError(
            f"No login within {RELOGIN_TIMEOUT_SECONDS // 60} minutes. "
            "Please run tax-login and retry."
        )
    page.context.storage_state(path=str(SESSION_FILE))
    print("Login detected, resuming download.")


def wait_for_login(
    page: Page,
    section: str,
    ready: Callable[[Page], Locator],
    timeout_seconds: float,
    *,
    checkpoint: Callable[[], None] | None = None,
) -> bool:
    """
    Wait until the user has logged in in ``page``, then open ``section`` and wait
    for ``ready(page)``. Return False if that does not happen within
    ``timeout_seconds``.

    After login E-Trade lands on whatever page it chooses (overview, portfolio,
    a notice), not necessarily the one we asked for, so we watch for the URL to
    leave the login screen and settle, then navigate to ``section`` ourselves.
    """
    url = STOCKPLAN_BASE_URL + section
    deadline = time.monotonic() + timeout_seconds
    last_url = ""
    settled_since = time.monotonic()
    while time.monotonic() < deadline:
        if checkpoint is not None:
            checkpoint()
        try:
            if ready(page).is_visible():
                return True
        except PlaywrightError:
            pass
        page.wait_for_timeout(1000)
        current = page.url
        if "login" in current or current != last_url:
            last_url = current
            settled_since = time.monotonic()
            continue
        if time.monotonic() - settled_since < RELOGIN_SETTLE_SECONDS:
            continue
        try:
            if section not in page.url:
                page.goto(url)
            page.wait_for_url(
                lambda u: section in u and "login" not in u, timeout=PAGE_LOAD_TIMEOUT_MS
            )
            ready(page).wait_for(timeout=PAGE_LOAD_TIMEOUT_MS)
        except Exception:
            # Not really logged in yet (or bounced again): keep waiting.
            last_url = ""
            continue
        return True
    return False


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


def history_start(year_dropdown: Locator) -> date:
    """January 1 of the oldest year E-Trade offers: the start of every download."""
    return date(earliest_listed_year(year_dropdown), 1, 1)


def apply_history_filter(
    page: Page,
    *,
    start: date,
    year_dropdown: Locator,
    benefit_type: str | None = None,
) -> None:
    """Select the "Custom" year range starting at ``start`` and apply it."""
    print("Setting filters...")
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


def request_payload(request: Request) -> dict[str, Any]:
    """The ``value`` object of a stock plan API request body, or {} if there is none."""
    try:
        body = json.loads(request.post_data or "")
    except ValueError:
        return {}
    value = body.get("value") if isinstance(body, dict) else None
    return value if isinstance(value, dict) else {}


def parse_api_date(raw: object) -> date | None:
    """Parse the API's M/D/YYYY dates ("1/1/2021", "01/1/2026"); None if unreadable."""
    try:
        month, day, year = (int(part) for part in str(raw).split("/"))
        return date(year, month, day)
    except ValueError:
        return None


def fetch_history(
    page: Page,
    *,
    api_path: str,
    year_dropdown: Locator,
    benefit_type: str | None = None,
) -> tuple[date, dict[str, Any], dict[str, Any]]:
    """
    Apply the full-history filter and capture the JSON the page fetches for it
    from ``api_path``.

    Returns the start date, the request's payload (it carries the
    ``encryptedEmployeeId`` that document links need) and the response's
    ``data`` object. Raises SessionError on an authentication failure and
    DownloadError if the response is missing or empty.
    """
    start = history_start(year_dropdown)

    def is_history_response(response: Response) -> bool:
        if api_path not in response.url:
            return False
        payload = request_payload(response.request)
        # The page also loads the current year on its own; wait for our range.
        return parse_api_date(payload.get("startDate")) == start and (
            benefit_type is None or payload.get("planTypeCode") == benefit_type
        )

    with page.expect_response(is_history_response, timeout=SPINNER_TIMEOUT_MS) as info:
        apply_history_filter(
            page, start=start, year_dropdown=year_dropdown, benefit_type=benefit_type
        )
    response = info.value
    if response.status in (401, 403):
        raise SessionError(f"E-Trade refused {api_path} (HTTP {response.status}); log in again")
    if not response.ok:
        raise DownloadError(f"{api_path}: HTTP {response.status} {response.status_text}")
    try:
        body = response.json()
    except ValueError as e:
        raise DownloadError(f"{api_path} did not return JSON: {e}") from e
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        message = body.get("message_type") if isinstance(body, dict) else None
        raise DownloadError(f"{api_path} returned no data (message: {message!r})")
    return start, request_payload(response.request), data


def _confirmations_ready(page: Page) -> Locator:
    return page.locator(BENEFIT_TYPE_SELECTOR)


def _employee_id(payload: dict[str, Any]) -> str:
    employee_id = str(payload.get("encryptedEmployeeId") or "")
    if not employee_id:
        raise DownloadError("the confirmations request carries no employee id")
    return employee_id


def stockplan_account(session_file: Path) -> str:
    """Read the current Stock Plan identity without downloading documents."""
    with stockplan_page(
        CONFIRMATIONS_SECTION, ready=_confirmations_ready, session_file=session_file
    ) as page:
        _, payload, _ = fetch_history(
            page,
            api_path=CONFIRMATIONS_API,
            year_dropdown=page.locator(YEAR_DROPDOWN_SELECTOR),
            benefit_type="G",
        )
    return _employee_id(payload)


class ConfirmationFile(NamedTuple):
    """One entry of E-Trade's confirmations list and the file it is saved as."""

    doc_id: str
    day: date
    name: str  # {prefix}_{YYYY-MM-DD}_{id}.pdf


def confirmation_files(
    confirmations: list[dict[str, Any]], filename_prefix: str
) -> list[ConfirmationFile]:
    """
    Map each entry of the confirmations API to the file it is saved as,
    ``{prefix}_{YYYY-MM-DD}_{id}.pdf``.

    Raises DownloadError if an entry has no id or an unreadable date, since a
    silently skipped confirmation is a vest missing from the report.
    """
    files: list[ConfirmationFile] = []
    for entry in confirmations:
        doc_id = str(entry.get("confirmationId") or "").strip()
        raw_date = entry.get("confirmationDate")
        try:
            day = datetime.strptime(str(raw_date), "%m/%d/%Y").date()
        except ValueError:
            day = None
        if not doc_id.isdigit() or day is None:
            raise DownloadError(f"unreadable confirmation entry {entry}")
        files.append(
            ConfirmationFile(doc_id, day, f"{filename_prefix}_{day.isoformat()}_{doc_id}.pdf")
        )
    return files


def unlisted_files(output_dir: Path, filename_prefix: str, ids: set[str]) -> list[Path]:
    """
    PDFs in ``output_dir`` named ``{prefix}_<date>_<id>.pdf`` whose id is not
    one E-Trade lists, e.g. older downloads named after a timestamp.
    """
    return sorted(
        path
        for path in output_dir.glob(f"{filename_prefix}_*.pdf")
        if path.stem.rsplit("_", 1)[-1] not in ids
    )


def pdf_url(benefit_type: str, employee_id: str, doc_id: str) -> str:
    endpoint, id_param = CONFIRMATION_PDFS[benefit_type]
    return f"{ETRADE_ORIGIN}{PDF_API}{endpoint}?eId={employee_id}&{id_param}={doc_id}"


def download_confirmations(
    *,
    benefit_type: str,
    output_dir: Path,
    filename_prefix: str,
    label: str,
    dates: set[date] | None = None,
    session_file: Path | None = None,
    interactive_relogin: bool = True,
    checkpoint: Callable[[int, int], None] | None = None,
) -> list[Path]:
    """
    Download the confirmation PDFs of ``benefit_type`` from the Stock Plan
    Confirmations page into ``output_dir``: all of them, or only those dated
    on one of ``dates``.

    The page's confirmations list gives each document's id, so files are named
    ``{prefix}_{YYYY-MM-DD}_{id}.pdf`` and those already present are skipped
    without contacting E-Trade. Every missing file is attempted; if any fails,
    DownloadError is raised at the end. If E-Trade logs the session out
    part-way, the script waits for the user to log in again and resumes.

    Returns the paths of the selected confirmations, all present on disk.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    section = CONFIRMATIONS_SECTION
    ready = _confirmations_ready

    def list_confirmations(page: Page) -> tuple[str, list[ConfirmationFile]]:
        _, payload, data = fetch_history(
            page,
            api_path=CONFIRMATIONS_API,
            year_dropdown=page.locator(YEAR_DROPDOWN_SELECTOR),
            benefit_type=benefit_type,
        )
        listing = data.get("confirmation") or {}
        if listing.get("hasError"):
            raise DownloadError(
                f"E-Trade could not list {label} confirmations: {listing.get('errorMessage')!r}"
            )
        return _employee_id(payload), confirmation_files(
            listing.get("confirmations") or [], filename_prefix
        )

    with stockplan_page(
        section, ready=ready, **({"session_file": session_file} if session_file is not None else {})
    ) as page:
        employee_id, listed = list_confirmations(page)
        files = listed if dates is None else [f for f in listed if f.day in dates]
        missing = [f for f in files if not (output_dir / f.name).exists()]
        scope = "" if dates is None else f" ({len(files)} on the requested dates)"
        print(
            f"E-Trade lists {len(listed)} {label} confirmation(s){scope}; "
            f"{len(files) - len(missing)} already downloaded, {len(missing)} to fetch."
        )

        failures = 0
        relogins = 0
        i = 0
        while i < len(missing):
            if checkpoint is not None:
                checkpoint(len(files) - len(missing) + i, len(files))
            doc_id, _, name = missing[i]
            try:
                if i:
                    page.wait_for_timeout(REQUEST_DELAY_SECONDS * 1000)
                _fetch_pdf(page, pdf_url(benefit_type, employee_id, doc_id), output_dir / name)
            except PlaywrightError as e:
                if page.is_closed():
                    raise ConfirmationBrowserClosed(
                        "Browser closed; stopping confirmation downloads."
                    ) from e
                failures += 1
                print(f"  ERROR: {name} failed after {PDF_ATTEMPTS} download attempts.")
                i += 1
                continue
            except DownloadError as e:
                if not _session_ended(page, section, e):
                    failures += 1
                    print(f"  ERROR: {e}")
                    i += 1
                    continue
                if not interactive_relogin:
                    raise SessionError("E-Trade session ended.") from e
                relogins += 1
                if relogins > MAX_RELOGINS:
                    raise SessionError(
                        f"E-Trade ended the session {relogins} times; giving up after "
                        f"{i} of {len(missing)} new {label} confirmation(s)."
                    ) from e
                wait_for_relogin(page, section, ready)
                employee_id, _ = list_confirmations(page)
                continue  # retry the same file
            i += 1
        if checkpoint is not None:
            checkpoint(len(files) - failures, len(files))

    stray = unlisted_files(output_dir, filename_prefix, {f.doc_id for f in listed})
    if stray:
        names = ", ".join(path.name for path in stray)
        print(
            f"  WARNING: {len(stray)} file(s) in {output_dir} are not among the {label} "
            f"confirmations E-Trade lists: {names}. The tax engine reads every PDF in that "
            "folder, so delete any that duplicate a listed confirmation (older downloads "
            "were sometimes named after a timestamp instead of the document id)."
        )
    if failures:
        raise DownloadError(
            f"{failures} of {len(missing)} {label} confirmation(s) could not be downloaded"
        )
    return [output_dir / f.name for f in files]


def _fetch_pdf(page: Page, url: str, file_path: Path) -> None:
    """Fetch one PDF with the browser session's cookies and save it to ``file_path``."""
    print(f"Downloading {file_path.name}...")
    for attempt in range(1, PDF_ATTEMPTS + 1):
        try:
            response = page.context.request.get(url)
            body = response.body()
            break
        except PlaywrightError:
            if page.is_closed() or attempt == PDF_ATTEMPTS:
                raise
            print(
                f"  Request failed for {file_path.name}; retrying ({attempt + 1}/{PDF_ATTEMPTS})."
            )
            page.wait_for_timeout(REQUEST_DELAY_SECONDS * 1000)
    if not response.ok or not body.startswith(b"%PDF"):
        raise DownloadError(
            f"{file_path.name}: HTTP {response.status}, {len(body)} bytes "
            f"of {response.headers.get('content-type', 'unknown type')} instead of a PDF"
        )
    partial = file_path.with_name(file_path.name + ".part")
    partial.write_bytes(body)
    partial.replace(file_path)
    print(f"Saved to {file_path}")


def _session_ended(page: Page, section: str, error: Exception) -> bool:
    """
    After a failed PDF fetch, reload the page to tell an expired session (E-Trade
    sends us to its login screen) from a problem with this one document.
    """
    try:
        page.goto(STOCKPLAN_BASE_URL + section)
        page.wait_for_timeout(2000)
    except Exception:
        return True
    ended = is_logged_out(page)
    if ended:
        print(f"  {error}; the E-Trade session has ended.")
    return ended
