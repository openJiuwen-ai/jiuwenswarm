"""Install the Chromium Headless Shell required by PPT RSI."""

import subprocess
import sys


def main() -> int:
    return subprocess.call(
        [sys.executable, "-m", "playwright", "install", "--only-shell", "chromium"]
    )


if __name__ == "__main__":
    sys.exit(main())
