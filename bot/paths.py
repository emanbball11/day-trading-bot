"""Where the bot keeps state that must survive between scheduled runs.

Scheduled runs start in fresh sessions and can't push to main, so state lives in
the project's shared folder (/mnt/project-files), which every run of this project
can read and write. Override with BOT_DATA_DIR. Falls back to the repo for local use.
"""
from __future__ import annotations

import os
from pathlib import Path

from .config import ROOT

PROJECT_FILES = Path("/mnt/project-files")


def data_dir() -> Path:
    env = os.environ.get("BOT_DATA_DIR")
    if env:
        d = Path(env)
    elif PROJECT_FILES.is_dir():
        d = PROJECT_FILES / "day-trading-bot" / "live-state"  # never the swing bot's folder
    else:
        d = ROOT
    d.mkdir(parents=True, exist_ok=True)
    return d


DATA = data_dir()
