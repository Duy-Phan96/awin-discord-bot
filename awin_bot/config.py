from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Config:
    discord_token: str = field(repr=False)
    awin_token: str = field(repr=False)
    guild_id: int
    database_path: str
    backup_folder: str | None = None
    # Awin partner IDs for the coupon category, see presets.py.
    excluded_partners: tuple[str, ...] = ()
    english_partners: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        """Read the settings. Errors name the variable and never its value."""
        values = {}
        for name in ("DISCORD_TOKEN", "AWIN_ACCESS_TOKEN", "DISCORD_GUILD_ID"):
            values[name] = env.get(name, "").strip()
            if not values[name]:
                raise ValueError(f"{name} is missing.")
        guild_id = values["DISCORD_GUILD_ID"]
        if not (guild_id.isascii() and guild_id.isdigit() and 17 <= len(guild_id) <= 20):
            raise ValueError("DISCORD_GUILD_ID must be a Discord server ID.")
        return cls(
            discord_token=values["DISCORD_TOKEN"],
            awin_token=values["AWIN_ACCESS_TOKEN"],
            guild_id=int(guild_id),
            database_path=env.get("DATABASE_PATH", "").strip() or "./data/awin.sqlite",
            backup_folder=env.get("BACKUP_FOLDER", "").strip() or None,
            excluded_partners=_partner_ids(env, "AWIN_EXCLUDED_PARTNERS"),
            english_partners=_partner_ids(env, "AWIN_ENGLISH_PARTNERS"),
        )


def _partner_ids(env: Mapping[str, str], name: str) -> tuple[str, ...]:
    ids = dict.fromkeys(env.get(name, "").replace(",", " ").split())
    if any(not (item.isascii() and item.isdigit() and len(item) <= 20) for item in ids):
        raise ValueError(f"{name} must be a list of numeric Awin partner IDs.")
    return tuple(ids)
