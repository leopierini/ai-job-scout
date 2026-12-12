"""CSV export of tracked jobs."""

import csv
import re
from io import StringIO
from pathlib import Path
from typing import TextIO

from jobscout import paths
from jobscout.errors import ConfigError
from jobscout.models import STATUS_LABELS, JobRow

CSV_COLUMNS = [
    "Fit score", "Title", "Company", "Location", "Salary", "Status", "Reason", "Flags", "Starts", "Deadline",
    "Posted", "Source", "Job URL", "Recruiter", "Recruiter title", "Recruiter contact", "Recruiter email", "Keyword", "Job ID",
]  # fmt: skip


_FORMULA = re.compile(r"^[\s\ufeff]*[=+@-]")


def _safe(text: str) -> str:
    """Neutralise spreadsheet formulas: scraped text is untrusted and Excel runs cells starting with = + - @."""
    return "'" + text if _FORMULA.match(text) else text


def _record(row: JobRow) -> list[str]:
    score = "" if row.score is None else str(row.score)
    return [score] + [_safe(cell) for cell in _text_cells(row)]


def _text_cells(row: JobRow) -> list[str]:
    return [
        row.title,
        row.company,
        row.location,
        row.salary,
        STATUS_LABELS[row.status],
        row.reason,
        "; ".join(row.flags),
        row.start_date,
        row.deadline,
        row.posted,
        row.source,
        row.url,
        row.recruiter,
        row.recruiter_title,
        row.recruiter_url,
        row.recruiter_email,
        row.keyword,
        row.pk,
    ]


def _write(rows: list[JobRow], stream: TextIO) -> None:
    ordered = sorted(rows, key=lambda r: -1 if r.score is None else r.score, reverse=True)
    writer = csv.writer(stream)
    writer.writerow(CSV_COLUMNS)
    writer.writerows(_record(r) for r in ordered)


def csv_download(rows: list[JobRow]) -> bytes:
    """The browser download never needs a second copy of the user's jobs on disk."""
    with StringIO(newline="") as stream:
        _write(rows, stream)
        return stream.getvalue().encode("utf-8-sig")


def csv_path(value: str) -> Path:
    """Resolve the same path for connection tests and automatic exports."""
    try:
        target = Path(value.strip()).expanduser() if value.strip() else paths.app_dir() / "jobs.csv"
    except RuntimeError:
        raise ConfigError("That home folder couldn't be found. Choose another CSV path.") from None
    _check_target(target)
    return target


def _check_target(path: Path) -> None:
    home = paths.app_dir()
    reserved = {paths.db_path(), home / "sample.db", paths.settings_path(), paths.secrets_path(), paths.profile_path()}
    for db in (paths.db_path(), home / "sample.db"):
        reserved.update(db.with_name(db.name + suffix) for suffix in ("-wal", "-shm", "-journal"))
    try:
        target = path.resolve()
        exists = target.exists()
        if any(
            target == file.resolve() or (exists and file.exists() and target.samefile(file))
            for file in reserved
        ):
            raise ConfigError("That file holds app data. Choose a separate CSV file.")
    except (OSError, RuntimeError, ValueError):
        raise ConfigError("That CSV path is invalid. Choose another file.") from None


def export_csv(rows: list[JobRow], path: Path) -> int:
    """Write the jobs, best score first, as UTF-8 with a BOM so Excel opens it cleanly."""
    _check_target(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with paths.atomic_text(path, encoding="utf-8-sig", newline="") as stream:
        _write(rows, stream)
    return len(rows)
