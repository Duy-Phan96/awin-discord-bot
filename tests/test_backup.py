import asyncio
import sqlite3

import pytest

from awin_bot import database as database_module
from awin_bot.backup import KEEP_DAILY, DailyBackup
from awin_bot.database import Database
from awin_bot.scheduler import Scheduler

DAY = 24 * 60 * 60


def test_a_running_database_is_backed_up_once_a_day(tmp_path):
    path = str(tmp_path / "awin.sqlite")
    database = Database(path)
    backup = DailyBackup(path, str(tmp_path / "backups"))
    database.select_account(1, "20", "My Community")
    assert backup.run(0)
    assert not backup.run(DAY - 1)
    database.select_account(1, "21", "Other")
    assert backup.run(DAY)

    files = sorted((tmp_path / "backups").iterdir())
    assert [file.name for file in files] == ["awin-1970-01-01.sqlite", "awin-1970-01-02.sqlite"]
    assert Database(str(files[0])).account(1).publisher_id == "20"
    assert Database(str(files[1])).account(1).publisher_id == "21"


def test_only_recent_daily_backups_are_kept(tmp_path):
    path = str(tmp_path / "awin.sqlite")
    Database(path)
    folder = tmp_path / "backups"
    folder.mkdir()
    upgrade = folder / "awin-before-upgrade-1.sqlite"
    upgrade.touch()
    for day in range(KEEP_DAILY + 3):
        DailyBackup(path, str(folder)).run(day * DAY)

    names = sorted(file.name for file in folder.iterdir())
    assert len(names) == KEEP_DAILY + 1
    assert names[0] == "awin-1970-01-04.sqlite"
    assert upgrade.exists()


def test_an_upgrade_is_preceded_by_a_backup(tmp_path, monkeypatch):
    path = str(tmp_path / "awin.sqlite")
    folder = tmp_path / "backups"
    migrations = database_module._MIGRATIONS
    monkeypatch.setattr(database_module, "_MIGRATIONS", migrations[:1])
    Database(path, backup_folder=str(folder)).close()
    assert not folder.exists()
    monkeypatch.setattr(database_module, "_MIGRATIONS", migrations)
    Database(path, backup_folder=str(folder)).close()

    copy = sqlite3.connect(folder / "awin-before-upgrade-1.sqlite")
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 1


def test_a_failed_backup_does_not_stop_the_bot():
    class Broken:
        def run(self, now):
            raise OSError("disk full")

    calls = []
    scheduler = Scheduler(None, None, None, 1, backup=Broken(), alive=lambda: calls.append("alive"))

    async def tick(now):
        calls.append("tick")

    scheduler.tick = tick

    async def run():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(scheduler.run(), 0.05)

    asyncio.run(run())
    assert calls == ["tick", "alive"]
