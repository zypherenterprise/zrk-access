"""Load repo-root .env before any auth config is read."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_REPO_ROOT = Path(__file__).resolve().parent.parent

for _name in (".env", ".env.local"):
    _path = _REPO_ROOT / _name
    if _path.is_file():
        load_dotenv(_path, override=True)


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()
