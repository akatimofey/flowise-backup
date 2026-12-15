"""Progress events sent from the backup worker thread to the GUI through a queue."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .resources import LABELS, ROUTES

# One stage per real unit of work; progress = completed stages / total.
STAGES = (['Detecting workspace', 'Reading server version']
          + [f'Exporting {LABELS[c]}' for c in ROUTES]
          + ['Mapping dependencies', 'Checking consistency', 'Writing manifest', 'Creating ZIP archive',
             'Verifying archive'])
TOTAL_STAGES = len(STAGES)


@dataclass(frozen=True)
class LogEvent:
    message: str
    level: str = 'info'  # info | ok | warn | error


@dataclass(frozen=True)
class ProgressEvent:
    completed: int
    total: int
    stage: str


@dataclass(frozen=True)
class ResultEvent:
    result: Any  # BackupResult


@dataclass(frozen=True)
class ErrorEvent:
    message: str
    hint: str | None = None
    partial_folder: str | None = None


@dataclass(frozen=True)
class FinishedEvent:
    pass
