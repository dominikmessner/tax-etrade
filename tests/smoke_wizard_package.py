"""Smoke-test the installed launcher and its bundled client without Node.js."""

import re
import shutil
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from tax_engine.web import launcher


def main() -> None:
    assert shutil.which("node") is None
    launched = False

    def open_browser(url: str) -> bool:
        nonlocal launched
        address = urlsplit(url)
        base = f"{address.scheme}://{address.netloc}"
        with urlopen(base) as homepage:
            html = homepage.read().decode()
        assets = re.findall(r'["\'](/assets/[^"\']+)["\']', html)
        assert any(asset.endswith(".js") for asset in assets)
        assert any(asset.endswith(".css") for asset in assets)
        for asset in assets:
            with urlopen(base + asset) as response:
                assert response.read()
        token = address.fragment.removeprefix("token=")
        bootstrap = Request(
            base + "/api/bootstrap",
            data=f'{{"token":"{token}"}}'.encode(),
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urlopen(bootstrap) as response:
            cookie = response.headers["Set-Cookie"].split(";")[0]
        quit_request = Request(
            base + "/api/quit", data=b"", headers={"Cookie": cookie, "Origin": base}
        )
        with urlopen(quit_request):
            pass
        launched = True
        return True

    launcher.webbrowser.open = open_browser
    assert launcher.main([]) == 0
    assert launched
    print("Packaged wizard served bundled JavaScript and CSS and shut down without Node.js.")


if __name__ == "__main__":
    main()
