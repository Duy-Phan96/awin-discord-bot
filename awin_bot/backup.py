from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

KEEP_DAILY = 14


def write_backup(database_path: str, target: Path) -> None:
    """Copy a database with the backup function of SQLite and check the copy."""
    target.parent.mkdir(parents=True, exist_ok=True)
    unfinished = target.with_suffix(".unfinished")
    unfinished.unlink(missing_ok=True)
    source = sqlite3.connect(database_path)
    copy = sqlite3.connect(unfinished)
    try:
        source.backup(copy)
        # One file is easier to copy and restore than a database with a separate log.
        copy.execute("PRAGMA journal_mode = DELETE")
        result = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        copy.close()
        source.close()
    if result != "ok":
        raise RuntimeError("The database backup is damaged.")
    unfinished.replace(target)


class DailyBackup:
    """Keeps one backup per UTC day."""

    def __init__(self, database_path: str, folder: str) -> None:
        self._database_path = database_path
        self._folder = Path(folder)

    def run(self, now: int) -> bool:
        """Write the backup of the day if it is missing. Returns whether one was written."""
        day = datetime.fromtimestamp(now, UTC).date()
        target = self._folder / f"awin-{day}.sqlite"
        if target.exists():
            return False
        write_backup(self._database_path, target)
        daily = sorted(self._folder.glob("awin-[0-9][0-9][0-9][0-9]-*.sqlite"))
        for old in daily[:-KEEP_DAILY]:
            old.unlink()
        return True
