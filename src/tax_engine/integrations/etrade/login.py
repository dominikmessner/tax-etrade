"""
Interactive login to E-Trade.

Opens a visible browser for the user to log in (including MFA) and stores the
resulting cookies/local storage in SESSION_FILE for the download scripts.

Every login starts from a clean browser rather than the saved session. Reusing
the old cookies includes those of E-Trade's bot detection, and once those are
flagged the login page never finishes loading; a fresh login, like clearing
cookies in a normal browser, gets new ones.

The browser is launched with a few settings that make it look like a regular
desktop Chrome rather than an automated one; without them E-Trade's login
page tends to refuse to load. See the README for the implications.
"""

import time
from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from .common import (
    SESSION_FILE,
    STOCKPLAN_BASE_URL,
    DownloadCancelled,
    SessionError,
    wait_for_login,
)

TARGET_SECTION = "benefitHistory"
TARGET_URL = STOCKPLAN_BASE_URL + TARGET_SECTION
LOGIN_TIMEOUT_SECONDS = 300  # 5 minutes; MFA can take a while


def login(
    session_file: Path | None = None, *, checkpoint: Callable[[], None] | None = None
) -> None:
    """
    Log in interactively and save the session to SESSION_FILE.

    Raises SessionError if no login happens within LOGIN_TIMEOUT_SECONDS; the saved
    session is then left as it was.
    """
    session_file = session_file or SESSION_FILE
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            args=[
                "--disable-blink-features=AutomationControlled",  # Hide automation flag
                "--disable-infobars",  # Remove "Chrome is being controlled" bar
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-extensions",
            ],
        )

        # Common browser context settings to appear more human
        context_options: dict[str, object] = {
            "viewport": {"width": 1920, "height": 1080},
            "user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "locale": "en-US",
            "timezone_id": "America/New_York",
        }

        print("Starting a new session")
        context = browser.new_context(**context_options)  # pyright: ignore[reportArgumentType]

        # Remove webdriver property to avoid detection
        context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined
            });

            // Override the plugins to appear more realistic
            Object.defineProperty(navigator, 'plugins', {
                get: () => [1, 2, 3, 4, 5]
            });

            // Override languages
            Object.defineProperty(navigator, 'languages', {
                get: () => ['en-US', 'en']
            });
        """)

        page = context.new_page()

        print(f"Navigating to {TARGET_URL}")
        page.goto(TARGET_URL)

        print("Please log in in the browser window.")
        # After login E-Trade may land on any page; wait_for_login takes us on to
        # Benefit History once the login screen is gone.
        try:
            logged_in = wait_for_login(
                page,
                TARGET_SECTION,
                lambda p: p.get_by_role("button", name="Download", exact=True),
                LOGIN_TIMEOUT_SECONDS,
                checkpoint=checkpoint,
            )
            if checkpoint is not None:
                checkpoint()
        except DownloadCancelled:
            browser.close()
            raise
        except PlaywrightError as exc:
            browser.close()
            raise SessionError("E-Trade login did not finish.") from exc
        if not logged_in:
            browser.close()
            raise SessionError(
                f"No login within {LOGIN_TIMEOUT_SECONDS // 60} minutes or Benefit History "
                f"did not load; {session_file} was left unchanged."
            )

        print("Successfully on the Stock Plan page.")

        session_file.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(session_file))
        print(f"Session saved to {session_file}")

        # Keep browser open for a moment to see result
        time.sleep(2)
        browser.close()


def main() -> int:
    try:
        login()
    except Exception as e:
        print(f"Login failed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
