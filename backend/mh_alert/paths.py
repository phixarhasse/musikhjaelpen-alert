import os
import sys
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"
DEFAULTS_DIR = PACKAGE_DIR / "defaults"


def data_dir() -> Path:
    """Where the database, media and logs live.

    Frozen (exe): a `data` folder next to the executable, so the app is portable.
    Otherwise: `./data` relative to the working directory. Override with MH_ALERT_DATA_DIR.
    """
    override = os.environ.get("MH_ALERT_DATA_DIR")
    if override:
        base = Path(override)
    elif getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent / "data"
    else:
        base = Path.cwd() / "data"
    base.mkdir(parents=True, exist_ok=True)
    return base
