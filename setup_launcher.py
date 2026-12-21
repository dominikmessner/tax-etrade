"""Install launcher dependencies only when the project setup changes."""

import hashlib
import subprocess
import sys
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent
    marker = Path(sys.prefix) / ".tax-engine-launcher"
    fingerprint = hashlib.sha256((root / "pyproject.toml").read_bytes()).hexdigest()
    if marker.is_file() and marker.read_text(encoding="ascii") == fingerprint:
        return
    subprocess.run([sys.executable, "-m", "pip", "install", "pip>=21.3"], cwd=root, check=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "-e", "."], cwd=root, check=True)
    marker.write_text(fingerprint, encoding="ascii")


if __name__ == "__main__":
    main()
