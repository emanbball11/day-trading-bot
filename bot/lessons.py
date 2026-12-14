"""The lessons file: what the bot has learned so far, read by every agent on every run.

It lives with the rest of the shared state (lessons.md in the state folder) so the end-of-day and
weekly reviews can add to it without a pull request. It is advice for the agents, never a rule:
code still enforces every limit in config.yaml, and any rule or config change is proposed to Ethan.
The first copy is seeded from lessons-seed.md in the repo.
"""
from __future__ import annotations

from pathlib import Path

from .config import ROOT
from .paths import DATA

LESSONS = DATA / "lessons.md"
SEED = ROOT / "lessons-seed.md"


def ensure() -> Path:
    if not LESSONS.exists():
        LESSONS.write_text(SEED.read_text())
    return LESSONS
