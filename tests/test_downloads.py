"""
Tests for the exit codes of the E-Trade download commands.

No browser is started: a missing session file is detected before Playwright
launches, which is enough to exercise the failure paths.
"""

from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
import pytest

from tax_engine import download_all, etrade_common
from tax_engine.etrade_common import DownloadError, SessionError, run_download
from tax_engine.etrade_download_espp import main as espp_main
from tax_engine.etrade_download_options import main as options_main
from tax_engine.etrade_download_orders import main as orders_main
from tax_engine.etrade_download_orders import merge_with_older_orders
from tax_engine.etrade_download_rsu import main as rsu_main


@pytest.fixture()
def no_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(etrade_common, "SESSION_FILE", tmp_path / "missing.json")


class TestRunDownload:
    def test_success_returns_zero(self) -> None:
        assert run_download(lambda: None) == 0

    def test_failure_returns_one_and_reports(self, capsys: pytest.CaptureFixture[str]) -> None:
        def step() -> None:
            raise DownloadError("3 of 5 RSU confirmation(s) could not be downloaded")

        assert run_download(step) == 1
        assert "3 of 5 RSU confirmation(s)" in capsys.readouterr().out


@pytest.mark.usefixtures("no_session")
class TestMissingSession:
    @pytest.mark.parametrize("command", [espp_main, orders_main, rsu_main, options_main])
    def test_each_command_exits_nonzero(
        self, command: object, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert callable(command)
        assert command() == 1
        assert "Please run tax-login" in capsys.readouterr().out

    def test_session_error_is_raised_not_printed(self) -> None:
        with pytest.raises(SessionError):
            etrade_common.download_confirmations(
                benefit_type="RS",
                output_dir=Path("input/rsu"),
                filename_prefix="RSU_Confirmation",
                label="RSU",
            )

    def test_download_all_exits_nonzero(self, capsys: pytest.CaptureFixture[str]) -> None:
        with patch.object(download_all, "login"):
            assert download_all.main() == 1
        out = capsys.readouterr().out
        assert "Completed with 4 failed step(s)" in out
        assert "All tasks completed" not in out


class TestDownloadAll:
    def test_all_steps_succeed(self, capsys: pytest.CaptureFixture[str]) -> None:
        steps = [("A", lambda: None), ("B", lambda: None)]
        with (
            patch.object(download_all, "login"),
            patch.object(download_all, "DOWNLOAD_STEPS", steps),
        ):
            assert download_all.main() == 0
        assert "All tasks completed" in capsys.readouterr().out

    def test_one_failed_step_still_runs_the_rest(self, capsys: pytest.CaptureFixture[str]) -> None:
        ran: list[str] = []

        def fail() -> None:
            ran.append("A")
            raise DownloadError("boom")

        steps = [("A", fail), ("B", lambda: ran.append("B"))]
        with (
            patch.object(download_all, "login"),
            patch.object(download_all, "DOWNLOAD_STEPS", steps),
        ):
            assert download_all.main() == 1
        assert ran == ["A", "B"]
        assert "A failed: boom" in capsys.readouterr().out

    def test_login_failure_exits_nonzero(self) -> None:
        with patch.object(download_all, "login", side_effect=RuntimeError("no browser")):
            assert download_all.main() == 1


class TestMergeWithOlderOrders:
    """A new orders download only covers E-Trade's window; older rows must survive."""

    @staticmethod
    def _row(order_date: str, qty: str = "10") -> dict[str, str]:
        return {
            "Execution Date": order_date,
            "Order Date": order_date,
            "Sold Qty.": qty,
            "Execution Price": "$100.00",
            "Benefit Type": "Restricted Stock",
        }

    def test_without_existing_file_returns_new(self, tmp_path: Path) -> None:
        new = pd.DataFrame([self._row("03/01/2025")])
        merged = merge_with_older_orders(new, tmp_path / "orders.xlsx", date(2024, 1, 1))
        assert merged.equals(new)

    def test_keeps_only_rows_before_window(self, tmp_path: Path) -> None:
        existing_file = tmp_path / "orders.xlsx"
        pd.DataFrame(
            [self._row("06/15/2022"), self._row("12/31/2023"), self._row("02/01/2024")]
        ).to_excel(existing_file, index=False)
        new = pd.DataFrame([self._row("02/01/2024"), self._row("03/01/2025")])

        merged = merge_with_older_orders(new, existing_file, date(2024, 1, 1))

        assert list(merged["Order Date"]) == [
            "06/15/2022",
            "12/31/2023",
            "02/01/2024",
            "03/01/2025",
        ]

    def test_keeps_rows_with_unreadable_order_date(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        existing_file = tmp_path / "orders.xlsx"
        pd.DataFrame([self._row("garbage")]).to_excel(existing_file, index=False)
        new = pd.DataFrame([self._row("03/01/2025")])

        merged = merge_with_older_orders(new, existing_file, date(2024, 1, 1))

        assert list(merged["Order Date"]) == ["garbage", "03/01/2025"]
        assert "unreadable Order Date" in capsys.readouterr().out


class FakePage:
    """Just enough of a Playwright Page for wait_for_relogin."""

    def __init__(self, urls: list[str]) -> None:
        self._urls = urls
        self.url = urls[0]
        self.saved_to: str | None = None
        self.context = self

    def wait_for_timeout(self, _ms: int) -> None:
        if len(self._urls) > 1:
            self._urls.pop(0)
        self.url = self._urls[0]

    def goto(self, url: str) -> None:
        self.url = url

    def wait_for_url(self, predicate: object, timeout: int) -> None:
        assert callable(predicate)
        if not predicate(self.url):
            raise TimeoutError

    def wait_for(self, timeout: int) -> None:
        pass

    def storage_state(self, path: str) -> None:
        self.saved_to = path


def _ready(page: Any) -> Any:
    return page


class TestWaitForRelogin:
    def test_is_logged_out(self) -> None:
        page: Any = FakePage(["https://us.etrade.com/etx/pxy/login"])
        assert etrade_common.is_logged_out(page)

    def test_resumes_and_saves_session_after_login(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(etrade_common, "RELOGIN_SETTLE_SECONDS", 0)
        page: Any = FakePage(
            [
                "https://us.etrade.com/etx/pxy/login",
                "https://us.etrade.com/etx/pxy/login",
                "https://us.etrade.com/etx/pxy/my-account",
            ]
        )
        etrade_common.wait_for_relogin(page, "orders", _ready)
        assert page.url.endswith("orders")
        assert page.saved_to == str(etrade_common.SESSION_FILE)

    def test_times_out_without_login(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(etrade_common, "RELOGIN_TIMEOUT_SECONDS", 0)
        page: Any = FakePage(["https://us.etrade.com/etx/pxy/login"])
        with pytest.raises(SessionError, match="No login within"):
            etrade_common.wait_for_relogin(page, "orders", _ready)
        assert page.saved_to is None
