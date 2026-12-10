import os
from pathlib import Path

ROOT = Path(os.environ.get("BRAIN_ROOT") or Path(__file__).resolve().parent.parent)
RAW = ROOT / "raw"
WIKI = ROOT / "wiki"
WEB = Path(__file__).resolve().parent.parent / "web"


def _read_env_file():
    values = {}
    path = ROOT / ".env"
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value:
            values[key] = value
    return values


def env(name, default=None, required=False):
    """Read from .env on every call so edits apply without restarting the server."""
    value = _read_env_file().get(name) or os.environ.get(name) or default
    if required and not value:
        raise RuntimeError("Missing %s in .env" % name)
    return value
