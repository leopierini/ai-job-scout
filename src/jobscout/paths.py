"""Locations of the user's data files. Nothing is ever written inside the repo."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

import platformdirs

APP_NAME = "ai-job-scout"


def app_dir() -> Path:
    """The app-data folder (JOBSCOUT_HOME overrides the OS default). Created if missing."""
    override = os.environ.get("JOBSCOUT_HOME")
    path = Path(override) if override else Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def settings_path() -> Path:
    return app_dir() / "settings.json"


def secrets_path() -> Path:
    return app_dir() / "secrets.json"


def profile_path() -> Path:
    return app_dir() / "profile.md"


def db_path() -> Path:
    return app_dir() / "jobscout.db"


@contextmanager
def atomic_text(path: Path, *, encoding: str = "utf-8", newline: str | None = None) -> Iterator[TextIO]:
    """Publish a complete file in one rename. Each writer owns a private file on the same volume."""
    stream = NamedTemporaryFile(
        mode="w", encoding=encoding, newline=newline, dir=path.parent, prefix=".jobscout-", suffix=".tmp",
        delete=False,
    )
    temp = Path(stream.name)
    try:
        with stream:
            yield stream
        temp.replace(path)  # Windows requires the handle closed before the rename.
    finally:
        temp.unlink(missing_ok=True)
