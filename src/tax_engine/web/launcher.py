"""Run the opt-in local tax wizard."""

import argparse
import asyncio
import secrets
import socket
import sys
import webbrowser
from pathlib import Path

import uvicorn
from uvicorn.server import Server

from .app import create_app

FRONTEND = Path(__file__).resolve().with_name("dist")


class WizardServer(Server):
    def __init__(self, config: uvicorn.Config, url: str, no_browser: bool) -> None:
        super().__init__(config)
        self.url = url
        self.no_browser = no_browser
        self.browser_failed = False

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if not self.started:
            return
        if not self.no_browser:
            try:
                if await asyncio.to_thread(webbrowser.open, self.url):
                    return
            except (OSError, webbrowser.Error):
                pass
        if sys.stdout.isatty():
            print(f"Open this one-time address in your browser: {self.url}", flush=True)
        else:
            print(
                "Could not open your browser. Run tax-ui --no-browser in an interactive terminal."
            )
            self.browser_failed = True
            self.should_exit = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=Path("input"))
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--frontend", type=Path, default=FRONTEND)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if not (args.frontend / "index.html").is_file():
        parser.error(
            "Frontend build not found. Use a packaged release or run npm ci and npm run build in frontend/."
        )
    if args.no_browser and not sys.stdout.isatty():
        parser.error("--no-browser needs an interactive terminal for the one-time address.")

    token = secrets.token_urlsafe(32)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        host = f"127.0.0.1:{port}"
        app = create_app(
            host=host,
            token=token,
            input_dir=args.input_dir,
            frontend=args.frontend,
            output_dir=args.output_dir,
            quit_server=lambda: setattr(server, "should_exit", True),
        )
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            access_log=False,
            proxy_headers=False,
            ws="none",
        )
        server = WizardServer(config, f"http://{host}/#token={token}", args.no_browser)
        server.run(sockets=[sock])
    return int(server.browser_failed or not server.started)
