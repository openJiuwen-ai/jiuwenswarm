"""Install an editable JiuwenSwarm checkout and prepare PPT RSI."""

import argparse
import logging
import subprocess
import sys
from pathlib import Path


logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
BROWSER_INSTALLER = ROOT / "scripts" / "install_ppt_rsi_browser.py"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--use-uv", action="store_true", help="Install Python dependencies with uv")
    args = parser.parse_args(argv)

    if args.use_uv:
        installer = ["uv", "pip", "install", "--python", sys.executable]
    else:
        installer = [sys.executable, "-m", "pip", "install"]
    try:
        status = subprocess.call([*installer, "-e", str(ROOT)], cwd=ROOT)
    except OSError as error:
        logger.error("Could not run the Python installer: %s", error)
        return 1
    if status:
        return status

    try:
        status = subprocess.call([sys.executable, str(BROWSER_INSTALLER)], cwd=ROOT)
    except OSError as error:
        logger.error("Could not run the PPT RSI browser installer: %s", error)
        status = 1
    if status:
        logger.warning(
            "Warning: JiuwenSwarm is installed, but PPT RSI is not ready. "
            "To retry, run this command in the same Python environment from the repository root:\n"
            "  python scripts/install_ppt_rsi_browser.py",
        )
    return 0


if __name__ == "__main__":
    logging.basicConfig(format="%(message)s")
    sys.exit(main())
