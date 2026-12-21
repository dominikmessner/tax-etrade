import asyncio
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from uvicorn.server import Server

from tax_engine.web import launcher


def test_setup_upgrades_old_pip_before_editable_install_and_skips_on_repeat(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    setup = runpy.run_path(str(root / "setup_launcher.py"))
    commands = []

    def install(args, *, cwd, check):
        assert cwd == root
        assert check
        commands.append(args[1:])

    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", install)
    setup["main"]()
    setup["main"]()
    assert commands == [
        ["-m", "pip", "install", "pip>=21.3"],
        ["-m", "pip", "install", "-e", "."],
    ]


@pytest.mark.parametrize("interactive", [True, False])
@pytest.mark.parametrize("raises", [True, False])
def test_browser_failure_fallback(monkeypatch, capsys, interactive, raises):
    async def startup(server, **_kwargs):
        server.started = True

    def open_browser(_url):
        if raises:
            raise launcher.webbrowser.Error("No browser")
        return False

    monkeypatch.setattr(Server, "startup", startup)
    monkeypatch.setattr(launcher.webbrowser, "open", open_browser)
    monkeypatch.setattr(
        launcher.sys,
        "stdout",
        SimpleNamespace(
            isatty=lambda: interactive, write=launcher.sys.stdout.write, flush=lambda: None
        ),
    )
    address = "http://127.0.0.1:1234/#token=test-only"
    server = launcher.WizardServer(launcher.uvicorn.Config(lambda *_: None), address, False)
    asyncio.run(server.startup())
    assert server.browser_failed is not interactive
    assert server.should_exit is not interactive
    output = capsys.readouterr().out
    if interactive:
        assert f"Open this one-time address in your browser: {address}" in output
    else:
        assert address not in output
        assert "tax-ui --no-browser" in output
